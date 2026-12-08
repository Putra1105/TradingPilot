"""Poll mark prices and close paper positions at stop loss / take profit.

Run with:  python -m app.workers.position_monitor
Prices between polls are not seen, so a wick that touches a level and comes back inside
one interval is missed. See ADR 0003.
"""

import logging
import time
from datetime import UTC, datetime

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings
from app.core.status import MONITOR_HEARTBEAT_KEY
from app.db.session import get_session_factory
from app.exchange.market_data import BinanceFuturesMarketData
from app.services.positions import monitor_open_positions

logger = logging.getLogger("tradepilot.position_monitor")


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    session_factory = get_session_factory()
    market_data = BinanceFuturesMarketData()
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)
    interval = settings.position_poll_seconds
    logger.info("position monitor started (poll every %ss, Binance public mark price)", interval)

    while True:
        started = time.monotonic()
        try:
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
