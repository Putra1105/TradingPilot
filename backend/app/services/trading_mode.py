"""Execution mode of a tenant (PAPER / TESTNET / REAL) and the adapters behind it.

REAL is real money (ADR 0008). A tenant can switch to REAL from the dashboard only when
every check of live_readiness passes, after typing REAL and the dashboard password. The
same checks run again before every real entry (resolve_target), so turning the server
permission off or removing the key stops new real orders at once. Switching back to PAPER
is always allowed; positions already open on an exchange keep being synced and protected.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.secrets import SecretBox
from app.db.models import ExchangeCredential, TradeEvent
from app.exchange.base import ExchangeAdapter
from app.exchange.binance_account import BinanceAccountClient, BinanceApiError
from app.exchange.binance_testnet import BinanceLiveAdapter, BinanceTestnetAdapter
from app.exchange.factory import LiveTradingForbidden
from app.exchange.paper import PaperExchangeAdapter
from app.services.account import MODES, get_or_create_settings
from app.services.auth import LoginRefused, check_password, has_password
from app.services.connections import BINANCE_USDM

logger = logging.getLogger(__name__)

CONFIRM_WORD = "REAL"
EMERGENCY_QUEUE_KEY = "tradepilot:emergency_stop"

PAPER_EXCHANGE = PaperExchangeAdapter.name
TESTNET_EXCHANGE = BinanceTestnetAdapter.name
LIVE_EXCHANGE = BinanceLiveAdapter.name
EXCHANGE_OF_MODE = {"PAPER": PAPER_EXCHANGE, "TESTNET": TESTNET_EXCHANGE, "REAL": LIVE_EXCHANGE}


class ModeRefused(Exception):
    """The mode change is not allowed. The message is user-facing (Indonesian)."""


def _credential(session: Session, tenant_id: uuid.UUID) -> ExchangeCredential | None:
    return session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.tenant_id == tenant_id,
            ExchangeCredential.exchange == BINANCE_USDM,
        )
    )


def live_readiness(session: Session, tenant_id: uuid.UUID, settings: Settings) -> list[str]:
    """What still blocks REAL mode. Empty when REAL may be used."""
    problems: list[str] = []
    if not settings.live_trading_enabled:
        problems.append("Izin mode Real belum dibuka di server. Jalankan: sudo tradepilot live on")
    if not has_password(session, tenant_id):
        problems.append(
            "Dashboard belum punya password. Jalankan di server: sudo tradepilot set-password"
        )
    row = _credential(session, tenant_id)
    if row is None:
        problems.append("API key Binance belum terhubung (halaman Koneksi).")
        return problems
    permissions = row.permissions
    if not permissions:
        problems.append(
            "Izin API key tidak bisa dicek. Hubungkan ulang key-nya di halaman Koneksi."
        )
        return problems
    if not permissions.get("futures"):
        problems.append("Izin Futures pada API key belum aktif (Enable Futures di Binance).")
    if permissions.get("withdrawals"):
        problems.append("Izin Withdraw pada API key masih aktif. Matikan dulu di Binance.")
    return problems


def live_warnings(session: Session, tenant_id: uuid.UUID) -> list[str]:
    row = _credential(session, tenant_id)
    if row is None or not row.permissions:
        return []
    if not row.permissions.get("ip_restricted"):
        return [
            "API key tidak dibatasi IP. Untuk uang asli sangat disarankan membatasinya ke IP "
            "server ini (butuh IP tetap, misalnya VPS)."
        ]
    return []


def current_mode(session: Session, tenant_id: uuid.UUID, settings: Settings) -> str:
    mode = get_or_create_settings(session, tenant_id, settings).execution_mode
    return mode if mode in MODES else "PAPER"


def set_mode(
    session: Session,
    redis: Redis,
    tenant_id: uuid.UUID,
    settings: Settings,
    mode: str,
    *,
    confirm: str | None = None,
    password: str | None = None,
    reason: str | None = None,
) -> str:
    """Change the tenant's mode. The caller commits. Raises ModeRefused."""
    if mode not in MODES:
        raise ModeRefused(f"Mode tidak dikenal: {mode}")
    row = get_or_create_settings(session, tenant_id, settings)
    previous = row.execution_mode
    if mode == "TESTNET" and not settings.testnet_available:
        raise ModeRefused(
            "Mode Testnet belum tersedia: isi BINANCE_TESTNET_API_KEY dan "
            "BINANCE_TESTNET_API_SECRET di server (sudo tradepilot config)."
        )
    if mode == "REAL":
        if problems := live_readiness(session, tenant_id, settings):
            raise ModeRefused(" ".join(problems))
        if (confirm or "").strip() != CONFIRM_WORD:
            raise ModeRefused(f"Ketik {CONFIRM_WORD} untuk mengonfirmasi mode uang asli.")
        try:
            check_password(session, redis, tenant_id, password or "")
        except LoginRefused as exc:
            raise ModeRefused("Password salah." if "salah" in str(exc) else str(exc)) from exc
    if previous == mode:
        return mode
    row.execution_mode = mode
    session.add(
        TradeEvent(
            tenant_id=tenant_id,
            entity_type="settings",
            entity_id=tenant_id,
            from_state=None,
            to_state="MODE_CHANGED",
            payload={"execution_mode": [previous, mode], **({"reason": reason} if reason else {})},
        )
    )
    return mode


def request_emergency_stop(
    session: Session, redis: Redis, tenant_id: uuid.UUID, settings: Settings
) -> None:
    """Back to PAPER now; the position monitor closes exchange positions on its next pass.

    The route only records the request: trading happens in the worker processes."""
    set_mode(session, redis, tenant_id, settings, "PAPER", reason="EMERGENCY_STOP")
    session.add(
        TradeEvent(
            tenant_id=tenant_id,
            entity_type="settings",
            entity_id=tenant_id,
            from_state=None,
            to_state="EMERGENCY_STOP_REQUESTED",
            payload=None,
        )
    )
    redis.rpush(EMERGENCY_QUEUE_KEY, str(tenant_id))


# ---- adapters ----------------------------------------------------------------------


def testnet_adapter(settings: Settings) -> BinanceTestnetAdapter:
    if not settings.testnet_available:
        raise LiveTradingForbidden("no testnet key on the server")
    assert settings.binance_testnet_api_key and settings.binance_testnet_api_secret
    return BinanceTestnetAdapter(
        api_key=settings.binance_testnet_api_key.get_secret_value(),
        api_secret=settings.binance_testnet_api_secret.get_secret_value(),
        base_url=settings.binance_testnet_base_url,
    )


def live_keys(session: Session, box: SecretBox, tenant_id: uuid.UUID) -> tuple[str, str]:
    row = _credential(session, tenant_id)
    if row is None:
        raise LiveTradingForbidden("no Binance key for this tenant")
    return box.decrypt(row.api_key_encrypted), box.decrypt(row.api_secret_encrypted)


def credential_version(session: Session, tenant_id: uuid.UUID) -> str | None:
    row = _credential(session, tenant_id)
    return None if row is None or row.verified_at is None else row.verified_at.isoformat()


AccountClientFactory = Callable[[str, str], BinanceAccountClient]


@dataclass(frozen=True, slots=True)
class ExecutionTarget:
    """Where a tenant's new entries go, and (REAL) the Binance balance to size them on."""

    mode: str
    adapter: ExchangeAdapter
    live_balance: Decimal | None = None
    live_available: Decimal | None = None


class TargetResolver:
    """Builds the execution target of a tenant for each new signal (worker)."""

    def __init__(
        self,
        settings: Settings,
        box: SecretBox,
        *,
        live_adapter_factory: Callable[[str, str], ExchangeAdapter] = BinanceLiveAdapter,
        account_client_factory: AccountClientFactory = BinanceAccountClient,
    ) -> None:
        self.settings = settings
        self.box = box
        self.paper = PaperExchangeAdapter()
        self._testnet: BinanceTestnetAdapter | None = None
        self._live: dict[tuple[uuid.UUID, str | None], ExchangeAdapter] = {}
        self._live_factory = live_adapter_factory
        self._account_factory = account_client_factory

    def __call__(self, session: Session, tenant_id: uuid.UUID) -> ExecutionTarget:
        mode = current_mode(session, tenant_id, self.settings)
        if mode == "TESTNET":
            if self._testnet is None:
                self._testnet = testnet_adapter(self.settings)
            return ExecutionTarget(mode, self._testnet)
        if mode != "REAL":
            return ExecutionTarget("PAPER", self.paper)

        # REAL: every check again, on every signal.
        if problems := live_readiness(session, tenant_id, self.settings):
            raise LiveTradingForbidden("REAL mode not ready: " + " ".join(problems))
        api_key, api_secret = live_keys(session, self.box, tenant_id)
        try:
            with self._account_factory(api_key, api_secret) as client:
                account = client.account()
        except BinanceApiError as exc:
            raise LiveTradingForbidden(f"cannot read the Binance balance: {exc.friendly}") from exc
        version = credential_version(session, tenant_id)
        adapter = self._live.get((tenant_id, version))
        if adapter is None:
            adapter = self._live_factory(api_key, api_secret)
            self._live[(tenant_id, version)] = adapter
        return ExecutionTarget(
            mode,
            adapter,
            live_balance=account.wallet_balance,
            live_available=account.available_balance,
        )
