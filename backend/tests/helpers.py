import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.risk import RiskLimits
from app.schemas.messages import IncomingSignalMessage
from app.services.account import TradingContext
from app.services.ingestion import IngestionConfig

CHAT_ID = "-100123"

LIMITS = RiskLimits(
    max_leverage=20,
    default_leverage=5,
    risk_per_trade_pct=Decimal("1"),
    max_stop_loss_distance_pct=Decimal("15"),
)
BALANCE = Decimal("10000")

INGESTION_CONFIG = IngestionConfig(
    limits=LIMITS,
    balance=BALANCE,
    duplicate_window=timedelta(minutes=10),
    max_signal_length=4000,
    max_signal_age=timedelta(minutes=5),
)

CONTEXT = TradingContext(
    limits=LIMITS,
    balance=BALANCE,
    available_margin=BALANCE,
    max_signal_age=INGESTION_CONFIG.max_signal_age,
)

VALID_LONG = """\U0001f680 #BTCUSDT LONG
Entry: 65000 - 65500
SL: 64000
TP1: 66000
TP2: 67000
Leverage: 10x
"""

VALID_SHORT = """ETH/USDT SHORT
Entry zone: 3500
Stop loss: 3600
Targets: 3400 - 3300 - 3200
"""


def make_message(
    tenant_id: uuid.UUID,
    text: str = VALID_LONG,
    message_id: str = "1",
    chat_id: str = CHAT_ID,
    received_at: datetime | None = None,
) -> IncomingSignalMessage:
    return IncomingSignalMessage(
        tenant_id=tenant_id,
        external_chat_id=chat_id,
        external_message_id=message_id,
        text=text,
        received_at=received_at or datetime.now(UTC),
    )
