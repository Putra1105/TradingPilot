"""Poll mark prices: fill waiting paper entries, close paper positions at SL / TP; keep exchange
(TESTNET and REAL) orders and positions in step with Binance; run emergency stops.

Run with:  python -m app.workers.position_monitor
Prices between polls are not seen, so a wick that touches a level and comes back inside
one interval is missed (paper only; exchange positions are protected by orders on Binance).
See ADR 0003, 0007 and 0008.
"""

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, union
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.secrets import SecretBox, get_secret_box
from app.core.status import MONITOR_HEARTBEAT_KEY
from app.db.models import Order, Position
from app.db.session import get_session_factory
from app.domain.enums import OrderStatus, PositionStatus
from app.exchange.binance_testnet import BinanceLiveAdapter, BinanceTestnetAdapter
from app.exchange.market_data import BinanceFuturesMarketData
from app.services.exchange_sync import emergency_close, reconcile_entries, sync_positions
from app.services.paper_entries import fill_paper_entries
from app.services.positions import monitor_open_positions
from app.services.trading_mode import (
    EMERGENCY_QUEUE_KEY,
    LIVE_EXCHANGE,
    TESTNET_EXCHANGE,
    credential_version,
    live_keys,
    testnet_adapter,
)

logger = logging.getLogger("tradepilot.position_monitor")

EXCHANGES = (TESTNET_EXCHANGE, LIVE_EXCHANGE)


class ExchangeAdapters:
    """Adapters for exchange positions, cached between passes (they cache symbol filters)."""

    def __init__(self, settings: Settings, box: SecretBox) -> None:
        self.settings = settings
        self.box = box
        self._testnet: BinanceTestnetAdapter | None = None
        self._live: dict[tuple[uuid.UUID, str | None], BinanceLiveAdapter] = {}

    def get(self, session: Session, tenant_id: uuid.UUID, exchange: str) -> BinanceTestnetAdapter:
        if exchange == TESTNET_EXCHANGE:
            if self._testnet is None:
                self._testnet = testnet_adapter(self.settings)
            return self._testnet
        # REAL positions are synced and protected even when REAL mode is off: only new
        # entries are gated. This needs the tenant's key to still be on the server.
        version = credential_version(session, tenant_id)
        adapter = self._live.get((tenant_id, version))
        if adapter is None:
            api_key, api_secret = live_keys(session, self.box, tenant_id)
            adapter = BinanceLiveAdapter(api_key, api_secret)
            self._live[(tenant_id, version)] = adapter
        return adapter


def exchange_work(session: Session) -> list[tuple[uuid.UUID, str]]:
    """(tenant, exchange) pairs with working entry orders or open positions on an exchange."""
    working = select(Order.tenant_id, Order.exchange).where(
        Order.exchange.in_(EXCHANGES),
        Order.status.in_((OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED)),
    )
    positions = (
        select(Position.tenant_id, Order.exchange)
        .join(Order, Order.id == Position.order_id)
        .where(Order.exchange.in_(EXCHANGES), Position.status == PositionStatus.OPEN)
    )
    return [(t, e) for t, e in session.execute(union(working, positions)).all()]


def run_emergency_stops(
    session_factory: sessionmaker[Session], redis: Redis, adapters: ExchangeAdapters
) -> int:
    """Handle every queued emergency stop: close the tenant's exchange positions."""
    handled = 0
    while (raw := redis.lpop(EMERGENCY_QUEUE_KEY)) is not None:
        try:
            tenant_id = uuid.UUID(str(raw))
            with session_factory() as session:
                pairs = [(t, e) for t, e in exchange_work(session) if t == tenant_id]
                built = [(e, adapters.get(session, t, e)) for t, e in pairs]
            for exchange, adapter in built:
                closed = emergency_close(session_factory, adapter, tenant_id)
                logger.warning(
                    "EMERGENCY STOP tenant %s on %s: %d closed", tenant_id, exchange, closed
                )
        except ValueError:
            logger.error("invalid emergency stop request dropped: %r", raw)
            continue
        except Exception:
            # Keep the request: it is retried on the next pass.
            redis.rpush(EMERGENCY_QUEUE_KEY, raw)
            raise
        handled += 1
    return handled


def sync_exchanges(
    session_factory: sessionmaker[Session], adapters: ExchangeAdapters, entry_timeout: timedelta
) -> None:
    with session_factory() as session:
        pairs = exchange_work(session)
    for tenant_id, exchange in pairs:
        try:
            with session_factory() as session:
                adapter = adapters.get(session, tenant_id, exchange)
            reconcile_entries(session_factory, adapter, entry_timeout, tenant_id=tenant_id)
            sync_positions(session_factory, adapter, tenant_id=tenant_id)
        except Exception:
            logger.exception("sync of %s for tenant %s failed; retrying", exchange, tenant_id)


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    session_factory = get_session_factory()
    market_data = BinanceFuturesMarketData()
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)
    interval = settings.position_poll_seconds
    adapters = ExchangeAdapters(settings, get_secret_box())
    entry_timeout = timedelta(seconds=settings.testnet_entry_timeout_seconds)
    paper_entry_timeout = timedelta(seconds=settings.paper_entry_timeout_seconds)
    logger.info("position monitor started (poll every %ss, Binance public mark price)", interval)

    while True:
        started = time.monotonic()
        try:
            run_emergency_stops(session_factory, redis, adapters)
        except Exception:
            logger.exception("emergency stop pass failed; retrying next interval")
        try:
            sync_exchanges(session_factory, adapters, entry_timeout)
            fill_paper_entries(session_factory, market_data, paper_entry_timeout)
            monitor_open_positions(session_factory, market_data)
        except Exception:
            logger.exception("monitor pass failed; retrying next interval")
        try:
            redis.set(
                MONITOR_HEARTBEAT_KEY, datetime.now(UTC).isoformat(), ex=max(60, interval * 10)
            )
        except RedisError as exc:
            logger.warning("could not write heartbeat: %s", exc)
        time.sleep(max(0.0, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    run()
