"""Dashboard connections: Binance API key (read-only) and the Telegram login.

Credentials are checked against the exchange / Telegram, then stored encrypted. Responses
never contain a secret: only masked hints. No order is ever sent from here.
"""

import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from redis import Redis
from redis.exceptions import RedisError

from app.api.deps import DbSession, TenantId
from app.api.routes.dashboard import RedisClient, _component
from app.core.config import Settings, get_settings
from app.core.secrets import SecretBox, get_secret_box
from app.core.status import LISTENER_HEARTBEAT_KEY, LISTENER_STATE_KEY
from app.exchange.binance_account import BinanceAccountClient
from app.schemas.connections import (
    BinanceAccountOut,
    BinanceKeyIn,
    BinanceStatusOut,
    ListenerStateOut,
    TelegramCodeIn,
    TelegramCredentialsIn,
    TelegramPasswordIn,
    TelegramPhoneIn,
    TelegramStatusOut,
)
from app.services.connections import (
    ClientFactory,
    ConnectionProblem,
    binance_account,
    binance_status,
    delete_binance_key,
    save_binance_key,
)
from app.telegram.web_login import (
    ClientFactory as TelegramClientFactory,
)
from app.telegram.web_login import (
    TelegramStatus,
    TelegramWebLogin,
    string_session_client,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/connections", tags=["connections"])

AppSettings = Annotated[Settings, Depends(get_settings)]
Box = Annotated[SecretBox, Depends(get_secret_box)]


def get_binance_client_factory() -> ClientFactory:
    return BinanceAccountClient


def get_telegram_client_factory() -> TelegramClientFactory:
    return string_session_client


BinanceFactory = Annotated[ClientFactory, Depends(get_binance_client_factory)]
TelegramFactory = Annotated[TelegramClientFactory, Depends(get_telegram_client_factory)]


def _problem(exc: ConnectionProblem) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


# -- Binance -------------------------------------------------------------------------------


def _binance_out(db: DbSession, tenant_id: uuid.UUID) -> BinanceStatusOut:
    s = binance_status(db, tenant_id)
    return BinanceStatusOut(
        connected=s.connected,
        api_key_hint=s.api_key_hint,
        permissions=s.permissions,
        verified_at=s.verified_at,
        warnings=s.warnings or [],
    )


@router.get("/binance", response_model=BinanceStatusOut)
def read_binance(db: DbSession, tenant_id: TenantId) -> BinanceStatusOut:
    return _binance_out(db, tenant_id)


@router.put("/binance", response_model=BinanceStatusOut)
def write_binance(
    body: BinanceKeyIn,
    db: DbSession,
    tenant_id: TenantId,
    box: Box,
    factory: BinanceFactory,
    redis: RedisClient,
) -> BinanceStatusOut:
    try:
        save_binance_key(
            db,
            box,
            tenant_id,
            body.api_key.get_secret_value(),
            body.api_secret.get_secret_value(),
            factory,
        )
    except ConnectionProblem as exc:
        db.rollback()
        raise _problem(exc) from None
    db.commit()
    _forget_account(redis, tenant_id)
    return _binance_out(db, tenant_id)


@router.delete("/binance", status_code=status.HTTP_204_NO_CONTENT)
def remove_binance(db: DbSession, tenant_id: TenantId, redis: RedisClient) -> Response:
    delete_binance_key(db, tenant_id)
    db.commit()
    _forget_account(redis, tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# The dashboard polls the account (Ringkasan, every few seconds, maybe in several tabs): one
# Binance request per tenant per ACCOUNT_CACHE_SECONDS at most, well inside the rate limit.
ACCOUNT_CACHE_SECONDS = 5


def _account_key(tenant_id: uuid.UUID) -> str:
    return f"tradepilot:binance_account:{tenant_id}"


def _forget_account(redis: Redis, tenant_id: uuid.UUID) -> None:
    try:
        redis.delete(_account_key(tenant_id))
    except RedisError as exc:
        logger.warning("cannot clear the account cache: %s", exc)


@router.get("/binance/account", response_model=BinanceAccountOut)
def read_binance_account(
    db: DbSession, tenant_id: TenantId, box: Box, factory: BinanceFactory, redis: RedisClient
) -> BinanceAccountOut:
    """The real Binance futures account, read-only (balances, open positions)."""
    try:
        cached = redis.get(_account_key(tenant_id))
    except RedisError:
        cached = None
    if cached:
        return BinanceAccountOut.model_validate_json(str(cached))
    try:
        account = binance_account(db, box, tenant_id, factory)
    except ConnectionProblem as exc:
        raise _problem(exc) from None
    out = BinanceAccountOut.model_validate(
        {
            "wallet_balance": account.wallet_balance,
            "unrealized_pnl": account.unrealized_pnl,
            "margin_balance": account.margin_balance,
            "available_balance": account.available_balance,
            "assets": [vars(a) for a in account.assets],
            "positions": [vars(p) for p in account.positions],
            "fetched_at": datetime.now(UTC),
        }
    )
    try:
        redis.set(_account_key(tenant_id), out.model_dump_json(), ex=ACCOUNT_CACHE_SECONDS)
    except RedisError as exc:
        logger.warning("cannot cache the account: %s", exc)
    return out


# -- Telegram ------------------------------------------------------------------------------


def _listener(redis: Redis) -> ListenerStateOut:
    component = _component(redis, LISTENER_HEARTBEAT_KEY)
    try:
        raw = redis.get(LISTENER_STATE_KEY)
    except RedisError as exc:
        logger.warning("cannot read listener state: %s", exc)
        raw = None
    state = json.loads(raw) if raw else {}
    return ListenerStateOut(
        online=component.online,
        last_seen=component.last_seen,
        state=state.get("state") if component.online else None,
        detail=state.get("detail"),
        source=state.get("source"),
        user=state.get("user"),
    )


def _login(
    db: DbSession,
    tenant_id: uuid.UUID,
    settings: Settings,
    box: SecretBox,
    redis: Redis,
    factory: TelegramClientFactory,
    *,
    require_listener_tenant: bool = True,
) -> TelegramWebLogin:
    if require_listener_tenant and settings.telegram_tenant_id != tenant_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Listener Telegram server ini terhubung ke tenant lain "
            "(TELEGRAM_TENANT_ID di .env). Buka dashboard dengan tenant itu.",
        )
    return TelegramWebLogin(
        db,
        box,
        redis,
        tenant_id,
        ttl_seconds=settings.telegram_login_ttl_seconds,
        client_factory=factory,
    )


def _telegram_out(login: TelegramWebLogin, redis: Redis, available: bool) -> TelegramStatusOut:
    s: TelegramStatus = login.status() if available else TelegramStatus(configured=False)
    return TelegramStatusOut(available=available, listener=_listener(redis), **vars(s))


@router.get("/telegram", response_model=TelegramStatusOut)
def read_telegram(
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    available = settings.telegram_tenant_id == tenant_id
    login = _login(db, tenant_id, settings, box, redis, factory, require_listener_tenant=False)
    out = _telegram_out(login, redis, available)
    db.commit()
    return out


def _run_step(
    login: TelegramWebLogin, redis: Redis, db: DbSession, step: Callable[[], object]
) -> TelegramStatusOut:
    try:
        step()
    except ConnectionProblem as exc:
        db.rollback()
        raise _problem(exc) from None
    except RedisError as exc:
        db.rollback()
        logger.warning("redis unavailable during Telegram login: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Redis tidak bisa dihubungi."
        ) from None
    db.commit()
    return _telegram_out(login, redis, True)


@router.put("/telegram/credentials", response_model=TelegramStatusOut)
def write_telegram_credentials(
    body: TelegramCredentialsIn,
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(
        login,
        redis,
        db,
        lambda: login.save_credentials(body.api_id, body.api_hash.get_secret_value()),
    )


@router.post("/telegram/login/start", response_model=TelegramStatusOut)
def telegram_login_start(
    body: TelegramPhoneIn,
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(login, redis, db, lambda: login.start(body.phone))


@router.post("/telegram/login/code", response_model=TelegramStatusOut)
def telegram_login_code(
    body: TelegramCodeIn,
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(login, redis, db, lambda: login.submit_code(body.code.get_secret_value()))


@router.post("/telegram/login/password", response_model=TelegramStatusOut)
def telegram_login_password(
    body: TelegramPasswordIn,
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(
        login, redis, db, lambda: login.submit_password(body.password.get_secret_value())
    )


@router.post("/telegram/login/cancel", response_model=TelegramStatusOut)
def telegram_login_cancel(
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(login, redis, db, login.cancel)


@router.post("/telegram/logout", response_model=TelegramStatusOut)
def telegram_logout(
    db: DbSession,
    tenant_id: TenantId,
    settings: AppSettings,
    box: Box,
    redis: RedisClient,
    factory: TelegramFactory,
) -> TelegramStatusOut:
    login = _login(db, tenant_id, settings, box, redis, factory)
    return _run_step(login, redis, db, login.logout)
