"""Turn an untrusted chat message into a stored, validated (or rejected) signal."""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Signal, SignalSource
from app.domain.enums import SignalStatus
from app.domain.parser import SignalParseError, content_hash, parse_signal
from app.domain.risk import RiskLimits, RiskViolation, build_trade_plan
from app.schemas.messages import IncomingSignalMessage
from app.services.events import transition

logger = logging.getLogger(__name__)


class IngestionOutcome(StrEnum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    DUPLICATE_MESSAGE = "DUPLICATE_MESSAGE"
    UNKNOWN_SOURCE = "UNKNOWN_SOURCE"


@dataclass(frozen=True, slots=True)
class IngestionResult:
    outcome: IngestionOutcome
    signal_id: uuid.UUID | None = None
    reject_code: str | None = None


@dataclass(frozen=True, slots=True)
class IngestionConfig:
    limits: RiskLimits
    balance: Decimal
    duplicate_window: timedelta
    max_signal_length: int
    max_signal_age: timedelta
    default_stop_loss_pct: Decimal | None = None


def _find_source(session: Session, message: IncomingSignalMessage) -> SignalSource | None:
    return session.scalar(
        select(SignalSource).where(
            SignalSource.tenant_id == message.tenant_id,
            SignalSource.kind == message.source_kind,
            SignalSource.external_chat_id == message.external_chat_id,
            SignalSource.enabled.is_(True),
        )
    )


def _find_existing(
    session: Session, message: IncomingSignalMessage, source: SignalSource
) -> Signal | None:
    return session.scalar(
        select(Signal).where(
            Signal.tenant_id == message.tenant_id,
            Signal.source_id == source.id,
            Signal.external_message_id == message.external_message_id,
        )
    )


def _reject(session: Session, signal: Signal, code: str, detail: str) -> IngestionResult:
    signal.reject_code = code
    signal.reject_detail = detail
    transition(session, signal, SignalStatus.REJECTED, {"code": code, "detail": detail})
    return IngestionResult(IngestionOutcome.REJECTED, signal.id, code)


def ingest_message(
    session: Session,
    message: IncomingSignalMessage,
    config: IngestionConfig,
    *,
    now: datetime | None = None,
) -> IngestionResult:
    """Store and validate one message. The caller commits."""
    now = now or datetime.now(UTC)
    source = _find_source(session, message)
    if source is None:
        logger.warning(
            "dropping message from untrusted chat tenant=%s chat=%s",
            message.tenant_id,
            message.external_chat_id,
        )
        return IngestionResult(IngestionOutcome.UNKNOWN_SOURCE)

    if existing := _find_existing(session, message, source):
        return IngestionResult(IngestionOutcome.DUPLICATE_MESSAGE, existing.id)

    digest = content_hash(message.text)
    signal = Signal(
        id=uuid.uuid4(),
        tenant_id=message.tenant_id,
        source_id=source.id,
        external_message_id=message.external_message_id,
        content_hash=digest,
        raw_text=message.text,
        received_at=message.received_at,
    )
    try:
        with session.begin_nested():
            transition(session, signal, SignalStatus.RECEIVED, {"source_id": str(source.id)})
            session.add(signal)
            session.flush()
    except IntegrityError:
        # Another worker stored the same message between our check and insert.
        existing = _find_existing(session, message, source)
        return IngestionResult(
            IngestionOutcome.DUPLICATE_MESSAGE, existing.id if existing else None
        )

    window_start = message.received_at - config.duplicate_window
    repost = session.scalar(
        select(Signal.id).where(
            Signal.tenant_id == message.tenant_id,
            Signal.content_hash == digest,
            Signal.received_at >= window_start,
            Signal.id != signal.id,
        )
    )
    if repost is not None:
        return _reject(session, signal, "DUPLICATE_CONTENT", f"same text as signal {repost}")

    age = now - message.received_at
    if age > config.max_signal_age:
        return _reject(
            session, signal, "STALE_SIGNAL", f"signal is {int(age.total_seconds())}s old"
        )

    try:
        parsed = parse_signal(
            message.text,
            max_length=config.max_signal_length,
            default_stop_loss_pct=config.default_stop_loss_pct,
        )
    except SignalParseError as exc:
        return _reject(session, signal, exc.code, exc.detail)

    signal.symbol = parsed.symbol
    signal.side = parsed.side
    signal.entry_low = parsed.entry_low
    signal.entry_high = parsed.entry_high
    signal.stop_loss = parsed.stop_loss
    signal.stop_loss_is_default = parsed.stop_loss_is_default
    signal.take_profits = [str(tp) for tp in parsed.take_profits]
    signal.leverage = parsed.leverage

    try:
        build_trade_plan(parsed, config.limits, config.balance)
    except RiskViolation as exc:
        return _reject(session, signal, exc.code, exc.detail)

    transition(session, signal, SignalStatus.ACCEPTED)
    return IngestionResult(IngestionOutcome.ACCEPTED, signal.id)
