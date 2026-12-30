"""Dashboard endpoints. Reads, plus edits to settings and trusted sources (data only).

No trading happens here: positions are opened by the worker and closed by the position
monitor. The execution mode is changed through routes/trading.py.
"""

import json
import logging
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import DbSession, RedisClient, TenantId, get_redis
from app.core.config import Settings, get_settings
from app.core.status import (
    HEARTBEAT_STALE_SECONDS,
    LISTENER_HEARTBEAT_KEY,
    MONITOR_HEARTBEAT_KEY,
    seen_chats_key,
)
from app.db.models import Order, Position, Signal, SignalSource, TradeEvent
from app.domain.enums import OrderStatus, PositionStatus, Side, SourceKind
from app.domain.positions import initial_margin, liquidation_price, pnl_pct, unrealized_pnl
from app.exchange.paper import PaperExchangeAdapter
from app.schemas.api import TradeEventOut
from app.schemas.dashboard import (
    CandidateChatOut,
    ComponentStatus,
    PositionDetailOut,
    PositionOut,
    SettingsOut,
    SettingsUpdate,
    SourceCreate,
    SourceOut,
    SourcePerformanceOut,
    SourceUpdate,
    SummaryOut,
    WaitingEntryOut,
    settings_payload,
)
from app.services.account import (
    get_or_create_settings,
    margin_in_use,
    open_positions,
    realized_pnl_total,
    update_settings,
    waiting_entry_margin,
)
from app.services.performance import initial_risk, r_multiple, source_performance

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["dashboard"])

AppSettings = Annotated[Settings, Depends(get_settings)]
Limit = Annotated[int, Query(ge=1, le=500)]


# Kept importable from here: tests override dashboard.get_redis.
__all__ = ["RedisClient", "get_redis", "router"]


def _source_names(db: Session, tenant_id: uuid.UUID) -> dict[uuid.UUID, str]:
    return dict(
        db.execute(
            select(SignalSource.id, SignalSource.name).where(SignalSource.tenant_id == tenant_id)
        ).all()
    )


def _position_out(
    position: Position,
    source_id: uuid.UUID | None = None,
    source_name: str | None = None,
    stop_loss_is_default: bool = False,
) -> PositionOut:
    data = {c: getattr(position, c) for c in PositionOut.model_fields if hasattr(position, c)}
    data["source_id"] = source_id
    data["source_name"] = source_name
    data["stop_loss_is_default"] = bool(stop_loss_is_default)
    data["liquidation_price"] = liquidation_price(
        Side(position.side), position.entry_price, position.leverage
    )
    data["initial_risk"] = initial_risk(position)
    data["r_multiple"] = r_multiple(position) if position.status == PositionStatus.CLOSED else None
    data["unrealized_pnl"] = (
        unrealized_pnl(
            Side(position.side),
            position.entry_price,
            position.last_mark_price,
            position.remaining_quantity,
        )
        if position.status == PositionStatus.OPEN
        else None
    )
    margin = initial_margin(position.remaining_quantity, position.entry_price, position.leverage)
    data["margin"] = margin
    data["unrealized_pnl_pct"] = pnl_pct(data["unrealized_pnl"], margin)
    data["realized_pnl_pct"] = pnl_pct(
        position.realized_pnl,
        initial_margin(position.quantity, position.entry_price, position.leverage),
    )
    return PositionOut.model_validate(data)


def _component(redis: Redis, key: str) -> ComponentStatus:
    try:
        raw = redis.get(key)
    except RedisError as exc:
        logger.warning("cannot read %s: %s", key, exc)
        raw = None
    if not raw:
        return ComponentStatus(last_seen=None, online=False)
    seen = datetime.fromisoformat(raw)
    fresh = datetime.now(UTC) - seen < timedelta(seconds=HEARTBEAT_STALE_SECONDS)
    return ComponentStatus(last_seen=seen, online=fresh)


@router.get("/summary", response_model=SummaryOut)
def summary(db: DbSession, tenant_id: TenantId, settings: AppSettings, redis: RedisClient):
    row = get_or_create_settings(db, tenant_id, settings)
    db.commit()
    realized = realized_pnl_total(db, tenant_id)
    balance = row.paper_starting_balance + realized
    opened = open_positions(db, tenant_id)
    unrealized = sum((_position_out(p).unrealized_pnl or Decimal(0) for p in opened), Decimal(0))
    used = margin_in_use(opened)

    closed_pnls = list(
        db.scalars(
            select(Position.realized_pnl).where(
                Position.tenant_id == tenant_id,
                Position.status == PositionStatus.CLOSED,
                Position.is_live.is_(False),
            )
        )
    )
    wins = sum(1 for p in closed_pnls if p > 0)
    losses = sum(1 for p in closed_pnls if p < 0)
    decided = wins + losses

    since = datetime.now(UTC) - timedelta(hours=24)
    recent = db.execute(
        select(Signal.status, Signal.reject_code).where(
            Signal.tenant_id == tenant_id, Signal.received_at >= since
        )
    ).all()

    return SummaryOut(
        paper_trading_enabled=settings.paper_trading_enabled,
        live_trading_enabled=settings.live_trading_enabled,
        execution_mode=row.execution_mode,
        live_open_positions=len(open_positions(db, tenant_id, live=True)),
        starting_balance=row.paper_starting_balance,
        realized_pnl=realized,
        realized_pnl_pct=pnl_pct(realized, row.paper_starting_balance),
        balance=balance,
        unrealized_pnl=unrealized,
        unrealized_pnl_pct=pnl_pct(unrealized, balance),
        equity=balance + unrealized,
        equity_change_pct=pnl_pct(
            balance + unrealized - row.paper_starting_balance, row.paper_starting_balance
        ),
        margin_in_use=used,
        available_margin=balance - used - waiting_entry_margin(db, tenant_id),
        open_positions=len(opened),
        closed_positions=len(closed_pnls),
        wins=wins,
        losses=losses,
        win_rate_pct=(Decimal(wins) * 100 / decided).quantize(Decimal("0.1")) if decided else None,
        signals_24h=dict(Counter(s for s, _ in recent)),
        rejections_24h=dict(Counter(c for _, c in recent if c)),
        components={
            "telegram_listener": _component(redis, LISTENER_HEARTBEAT_KEY),
            "position_monitor": _component(redis, MONITOR_HEARTBEAT_KEY),
        },
    )


@router.get("/positions", response_model=list[PositionOut])
def list_positions(
    db: DbSession,
    tenant_id: TenantId,
    position_status: Annotated[Literal["OPEN", "CLOSED"] | None, Query(alias="status")] = None,
    source_id: uuid.UUID | None = None,
    limit: Limit = 100,
) -> list[PositionOut]:
    stmt = (
        select(Position, Signal.source_id, Signal.stop_loss_is_default)
        .join(Signal, Signal.id == Position.signal_id)
        .where(Position.tenant_id == tenant_id)
    )
    if position_status:
        stmt = stmt.where(Position.status == position_status)
    if source_id:
        stmt = stmt.where(Signal.source_id == source_id)
    order = Position.closed_at.desc() if position_status == "CLOSED" else Position.opened_at.desc()
    names = _source_names(db, tenant_id)
    return [
        _position_out(p, sid, names.get(sid), default_sl)
        for p, sid, default_sl in db.execute(stmt.order_by(order).limit(limit))
    ]


@router.get("/entries/waiting", response_model=list[WaitingEntryOut])
def list_waiting_entries(
    db: DbSession, tenant_id: TenantId, settings: AppSettings
) -> list[WaitingEntryOut]:
    """Entry orders that wait for the market price to reach them, newest first."""
    rows = db.execute(
        select(Order, Signal)
        .join(Signal, Signal.id == Order.signal_id)
        .where(
            Order.tenant_id == tenant_id,
            Order.status.in_((OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED)),
        )
        .order_by(Order.created_at.desc())
    ).all()
    names = _source_names(db, tenant_id)
    out = []
    for order, signal in rows:
        paper = order.exchange == PaperExchangeAdapter.name
        seconds = (
            settings.paper_entry_timeout_seconds
            if paper
            else settings.testnet_entry_timeout_seconds
        )
        out.append(
            WaitingEntryOut(
                id=order.id,
                source_name=names.get(signal.source_id),
                symbol=order.symbol,
                side=order.side,
                leverage=order.leverage,
                is_live=not order.is_paper,
                entry_low=signal.entry_low,
                entry_high=signal.entry_high,
                price=order.price,
                stop_loss=order.stop_loss,
                take_profits=[Decimal(tp) for tp in order.take_profits],
                created_at=order.created_at,
                expires_at=order.created_at + timedelta(seconds=seconds),
            )
        )
    return out


@router.get("/positions/{position_id}", response_model=PositionDetailOut)
def get_position(db: DbSession, tenant_id: TenantId, position_id: uuid.UUID) -> PositionDetailOut:
    position = db.scalar(
        select(Position).where(Position.id == position_id, Position.tenant_id == tenant_id)
    )
    if position is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "position not found")
    source_id, default_sl = db.execute(
        select(Signal.source_id, Signal.stop_loss_is_default).where(Signal.id == position.signal_id)
    ).one()
    out = _position_out(
        position, source_id, _source_names(db, tenant_id).get(source_id), default_sl
    )
    events = db.scalars(
        select(TradeEvent)
        .where(TradeEvent.tenant_id == tenant_id, TradeEvent.entity_id == position.id)
        .order_by(TradeEvent.created_at)
    )
    return PositionDetailOut.model_validate(
        {
            **out.model_dump(),
            "events": [TradeEventOut.model_validate(e) for e in events],
        }
    )


@router.get("/settings", response_model=SettingsOut)
def read_settings(db: DbSession, tenant_id: TenantId, settings: AppSettings) -> SettingsOut:
    row = get_or_create_settings(db, tenant_id, settings)
    db.commit()
    return settings_payload(
        row, paper=settings.paper_trading_enabled, live=settings.live_trading_enabled
    )


@router.put("/settings", response_model=SettingsOut)
def write_settings(
    body: SettingsUpdate, db: DbSession, tenant_id: TenantId, settings: AppSettings
) -> SettingsOut:
    row = get_or_create_settings(db, tenant_id, settings)
    changes = body.model_dump(exclude_none=True)
    max_leverage = changes.get("max_leverage", row.max_leverage)
    default_leverage = changes.get("default_leverage", row.default_leverage)
    if default_leverage > max_leverage:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "default_leverage cannot exceed max_leverage",
        )
    update_settings(db, row, changes)
    db.commit()
    return settings_payload(
        row, paper=settings.paper_trading_enabled, live=settings.live_trading_enabled
    )


@router.get("/settings/history", response_model=list[TradeEventOut])
def settings_history(db: DbSession, tenant_id: TenantId, limit: Limit = 50) -> list[TradeEvent]:
    return list(
        db.scalars(
            select(TradeEvent)
            .where(TradeEvent.tenant_id == tenant_id, TradeEvent.entity_type == "settings")
            .order_by(TradeEvent.created_at.desc())
            .limit(limit)
        )
    )


@router.get("/sources", response_model=list[SourceOut])
def list_sources(db: DbSession, tenant_id: TenantId) -> list[SignalSource]:
    return list(
        db.scalars(
            select(SignalSource)
            .where(SignalSource.tenant_id == tenant_id)
            .order_by(SignalSource.created_at)
        )
    )


@router.post("/sources", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
def create_source(body: SourceCreate, db: DbSession, tenant_id: TenantId) -> SignalSource:
    source = SignalSource(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        kind=SourceKind.TELEGRAM,
        external_chat_id=body.external_chat_id,
        name=body.name,
        enabled=True,
    )
    db.add(source)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "this chat is already a source") from None
    return source


@router.patch("/sources/{source_id}", response_model=SourceOut)
def update_source(
    source_id: uuid.UUID, body: SourceUpdate, db: DbSession, tenant_id: TenantId
) -> SignalSource:
    source = db.scalar(
        select(SignalSource).where(
            SignalSource.id == source_id, SignalSource.tenant_id == tenant_id
        )
    )
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    if body.enabled is not None:
        source.enabled = body.enabled
    if body.name is not None:
        source.name = body.name
    db.commit()
    return source


@router.get("/sources/performance", response_model=list[SourcePerformanceOut])
def sources_performance(db: DbSession, tenant_id: TenantId) -> list[dict]:
    """Per Telegram group: signal validity, win rate, PnL, average ROE and R."""
    return source_performance(db, tenant_id)


@router.get("/sources/candidates", response_model=list[CandidateChatOut])
def source_candidates(
    db: DbSession, tenant_id: TenantId, redis: RedisClient
) -> list[CandidateChatOut]:
    """Groups and channels the listener has seen messages from that are not sources yet."""
    try:
        raw = redis.hgetall(seen_chats_key(tenant_id))
    except RedisError as exc:
        logger.warning("cannot read seen chats: %s", exc)
        return []
    known = set(
        db.scalars(select(SignalSource.external_chat_id).where(SignalSource.tenant_id == tenant_id))
    )
    chats = [
        CandidateChatOut.model_validate(json.loads(v)) for k, v in raw.items() if k not in known
    ]
    return sorted(chats, key=lambda c: c.last_seen, reverse=True)
