"""Consume raw signal messages from Redis, ingest them, and paper-execute accepted ones.

Queue contract: JSON matching IncomingSignalMessage, RPUSHed onto SIGNAL_QUEUE_KEY by a
listener (app.telegram.listener). Each item is moved atomically to a
processing list while it is handled; failures go to a dead-letter list, nothing is dropped
silently. Run with:  python -m app.workers.signal_worker
"""

import json
import logging
import time
import uuid
from datetime import timedelta

from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.models import Order, Signal
from app.db.session import get_session_factory
from app.domain.enums import SignalStatus
from app.exchange.base import ExchangeAdapter
from app.exchange.factory import get_exchange_adapter
from app.schemas.messages import IncomingSignalMessage
from app.services.account import TradingContext, load_trading_context
from app.services.execution import execute_signal
from app.services.ingestion import IngestionConfig, IngestionOutcome, ingest_message

logger = logging.getLogger("tradepilot.worker")

RESUME_INTERVAL_SECONDS = 60
QUEUE_BLOCK_SECONDS = 5
REDIS_RETRY_SECONDS = 3


def ingestion_config(settings: Settings, context: TradingContext) -> IngestionConfig:
    return IngestionConfig(
        limits=context.limits,
        balance=context.balance,
        duplicate_window=timedelta(seconds=settings.duplicate_signal_window_seconds),
        max_signal_length=settings.max_signal_length,
        max_signal_age=context.max_signal_age,
        default_stop_loss_pct=context.default_stop_loss_pct,
    )


def _execute(
    session_factory: sessionmaker[Session],
    tenant_id: uuid.UUID,
    signal_id: uuid.UUID,
    adapter: ExchangeAdapter,
    settings: Settings,
) -> Order | None:
    with session_factory() as session:
        # Fresh context: balance and free margin may have changed since ingestion.
        context = load_trading_context(session, tenant_id, settings)
        session.commit()
        return execute_signal(
            session, tenant_id=tenant_id, signal_id=signal_id, adapter=adapter, context=context
        )


def process_message(
    session_factory: sessionmaker[Session],
    message: IncomingSignalMessage,
    adapter: ExchangeAdapter,
    settings: Settings,
) -> IngestionOutcome:
    with session_factory() as session:
        context = load_trading_context(session, message.tenant_id, settings)
        result = ingest_message(session, message, ingestion_config(settings, context))
        session.commit()
    logger.info(
        "ingested tenant=%s message=%s outcome=%s code=%s",
        message.tenant_id,
        message.external_message_id,
        result.outcome,
        result.reject_code,
    )

    if result.outcome == IngestionOutcome.ACCEPTED and result.signal_id is not None:
        order = _execute(session_factory, message.tenant_id, result.signal_id, adapter, settings)
        logger.info("signal %s -> order %s", result.signal_id, order.id if order else None)
    return result.outcome


def resume_unfinished(
    session_factory: sessionmaker[Session], adapter: ExchangeAdapter, settings: Settings
) -> int:
    """Retry signals stuck in ACCEPTED (e.g. the exchange timed out, or the worker crashed
    between ingest and execute). Safe to repeat: execution is idempotent per signal."""
    with session_factory() as session:
        stuck = session.execute(
            select(Signal.tenant_id, Signal.id)
            .where(Signal.status == SignalStatus.ACCEPTED)
            .order_by(Signal.received_at)
            .limit(100)
        ).all()
    for tenant_id, signal_id in stuck:
        try:
            _execute(session_factory, tenant_id, signal_id, adapter, settings)
        except Exception:
            logger.exception("resume failed for signal %s", signal_id)
    return len(stuck)


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    adapter = get_exchange_adapter(settings)
    session_factory = get_session_factory()
    # The socket timeout must exceed the BLMOVE block time, or every idle wait times out.
    redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=QUEUE_BLOCK_SECONDS + 10,
        health_check_interval=30,
    )
    inbox = settings.signal_queue_key
    processing = f"{inbox}:processing"
    dead_letter = f"{inbox}:dead"
    logger.info("worker started (exchange=%s, paper=%s)", adapter.name, not adapter.is_live)

    # Single-worker deployment: anything left in "processing" was interrupted by a crash.
    # Re-queue it; ingestion and execution are idempotent, so reprocessing is safe.
    recovered = 0
    while redis.lmove(processing, inbox, src="RIGHT", dest="LEFT") is not None:
        recovered += 1
    if recovered:
        logger.warning("re-queued %d message(s) interrupted by a previous crash", recovered)

    last_resume = 0.0
    while True:
        if time.monotonic() - last_resume >= RESUME_INTERVAL_SECONDS:
            resume_unfinished(session_factory, adapter, settings)
            last_resume = time.monotonic()

        try:
            raw = redis.blmove(
                inbox, processing, timeout=QUEUE_BLOCK_SECONDS, src="LEFT", dest="RIGHT"
            )
        except RedisError as exc:
            logger.warning("redis unavailable (%s); retrying in %ss", exc, REDIS_RETRY_SECONDS)
            time.sleep(REDIS_RETRY_SECONDS)
            continue
        if raw is None:
            continue
        try:
            message = IncomingSignalMessage.model_validate(json.loads(raw))
            process_message(session_factory, message, adapter, settings)
        except (json.JSONDecodeError, ValidationError) as exc:
            logger.error("invalid queue payload, dead-lettered: %s", exc)
            redis.rpush(dead_letter, raw)
        except Exception:
            logger.exception("processing failed, dead-lettered")
            redis.rpush(dead_letter, raw)
        finally:
            redis.lrem(processing, 1, raw)


if __name__ == "__main__":
    run()
