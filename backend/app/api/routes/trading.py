"""Execution mode (PAPER / TESTNET / REAL) and the emergency stop. See ADR 0008.

No order is placed here: switching mode is a settings change, and the emergency stop only
queues a request that the position monitor carries out on its next pass.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, SecretStr
from redis.exceptions import RedisError

from app.api.deps import DbSession, RedisClient, TenantId
from app.core.config import Settings, get_settings
from app.services.account import get_or_create_settings, open_positions
from app.services.auth import has_password
from app.services.trading_mode import (
    CONFIRM_WORD,
    EMERGENCY_QUEUE_KEY,
    ModeRefused,
    live_readiness,
    live_warnings,
    request_emergency_stop,
    set_mode,
)

router = APIRouter(prefix="/api/v1/trading", tags=["trading"])

AppSettings = Annotated[Settings, Depends(get_settings)]
Mode = Literal["PAPER", "TESTNET", "REAL"]


class ModeOut(BaseModel):
    mode: str
    testnet_available: bool
    live_allowed_on_server: bool
    password_set: bool
    live_ready: bool
    live_problems: list[str]
    live_warnings: list[str]
    live_open_positions: int
    emergency_pending: bool
    confirm_word: str = CONFIRM_WORD


class ModeIn(BaseModel):
    mode: Mode
    confirm: str | None = Field(default=None, max_length=16)
    password: SecretStr | None = Field(default=None, max_length=256)


def _mode_out(db: DbSession, redis: RedisClient, tenant_id, settings: Settings) -> ModeOut:
    row = get_or_create_settings(db, tenant_id, settings)
    problems = live_readiness(db, tenant_id, settings)
    try:
        pending = str(tenant_id) in (redis.lrange(EMERGENCY_QUEUE_KEY, 0, -1) or [])
    except RedisError:
        pending = False
    return ModeOut(
        mode=row.execution_mode,
        testnet_available=settings.testnet_available,
        live_allowed_on_server=settings.live_trading_enabled,
        password_set=has_password(db, tenant_id),
        live_ready=not problems,
        live_problems=problems,
        live_warnings=live_warnings(db, tenant_id),
        live_open_positions=len(open_positions(db, tenant_id, live=True)),
        emergency_pending=pending,
    )


@router.get("/mode", response_model=ModeOut)
def read_mode(
    db: DbSession, redis: RedisClient, tenant_id: TenantId, settings: AppSettings
) -> ModeOut:
    out = _mode_out(db, redis, tenant_id, settings)
    db.commit()
    return out


@router.put("/mode", response_model=ModeOut)
def change_mode(
    body: ModeIn, db: DbSession, redis: RedisClient, tenant_id: TenantId, settings: AppSettings
) -> ModeOut:
    try:
        set_mode(
            db,
            redis,
            tenant_id,
            settings,
            body.mode,
            confirm=body.confirm,
            password=body.password.get_secret_value() if body.password else None,
        )
    except ModeRefused as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except RedisError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "redis unavailable") from exc
    db.commit()
    return _mode_out(db, redis, tenant_id, settings)


@router.post("/emergency-stop", response_model=ModeOut)
def emergency_stop(
    db: DbSession, redis: RedisClient, tenant_id: TenantId, settings: AppSettings
) -> ModeOut:
    """Back to PAPER at once, and close every position on an exchange (next monitor pass)."""
    try:
        request_emergency_stop(db, redis, tenant_id, settings)
    except RedisError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "redis unavailable") from exc
    db.commit()
    return _mode_out(db, redis, tenant_id, settings)
