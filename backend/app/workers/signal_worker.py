"""Consume raw signal messages from Redis, ingest them, and paper-execute accepted ones.

Queue contract: JSON matching IncomingSignalMessage, RPUSHed onto SIGNAL_QUEUE_KEY by a
listener (the Telegram listener is not built yet). Each item is moved atomically to a
processing list while it is handled; failures go to a dead-letter list, nothing is dropped
silently. Run with:  python -m app.workers.signal_worker
"""

import json
import logging
import time
from datetime import timedelta

from pydantic import ValidationError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.models import Signal
from app.db.session import get_session_factory
from app.domain.enums import SignalStatus
from app.exchange.base import ExchangeAdapter
from app.exchange.factory import get_exchange_adapter
from app.schemas.messages import IncomingSignalMessage
from app.services.execution import execute_signal
from app.services.ingestion import IngestionConfig, IngestionOutcome, ingest_message

logger = logging.getLogger("tradepilot.worker")

RESUME_INTERVAL_SECONDS = 60
QUEUE_BLOCK_SECONDS = 5
REDIS_RETRY_SECONDS = 3


def ingestion_config(settings: Settings) -> IngestionConfig:
    return IngestionConfig(
        limits=settings.risk_limits(),
        balance=settings.paper_starting_balance_usdt,
        duplicate_window=timedelta(seconds=settings.duplicate_signal_window_seconds),
        max_signal_length=settings.max_signal_length,
        max_signal_age=timedelta(seconds=settings.max_signal_age_seconds),
    )


def process_message(
    session_factory: sessionmaker[Session],
    message: IncomingSignalMessage,
    adapter: ExchangeAdapter,
    settings: Settings,
) -> IngestionOutcome:
    config = ingestion_config(settings)
    with session_factory() as session:
        result = ingest_message(session, message, config)
        session.commit()
    logger.info(
        "ingested tenant=%s message=%s outcome=%s code=%s",
        message.tenant_id,
        message.external_message_id,
        result.outcome,
        result.reject_code,
    )

    if result.outcome == IngestionOutcome.ACCEPTED and result.signal_id is not None:
        with session_factory() as session:
            order = execute_signal(
                session,
                tenant_id=message.tenant_id,
                signal_id=result.signal_id,
                adapter=adapter,
                limits=config.limits,
                balance=config.balance,
                max_signal_age=config.max_signal_age,
            )
        logger.info("signal %s -> order %s", result.signal_id, order.id if order else None)
    return result.outcome


def resume_unfinished(
    session_factory: sessionmaker[Session], adapter: ExchangeAdapter, settings: Settings
) -> int:
    """Retry signals stuck in ACCEPTED (e.g. the exchange timed out, or the worker crashed
    between ingest and execute). Safe to repeat: execution is idempotent per signal."""
    config = ingestion_config(settings)
    with session_factory() as session:
        stuck = session.execute(
            select(Signal.tenant_id, Signal.id)
            .where(Signal.status == SignalStatus.ACCEPTED)
            .order_by(Signal.received_at)
            .limit(100)
        ).all()
    for tenant_id, signal_id in stuck:
        try:
            with session_factory() as session:
                execute_signal(
                    session,
                    tenant_id=tenant_id,
                    signal_id=signal_id,
                    adapter=adapter,
                    limits=config.limits,
                    balance=config.balance,
                    max_signal_age=config.max_signal_age,
                )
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
