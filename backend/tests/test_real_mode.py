"""REAL mode (ADR 0008): dashboard login, the checks before REAL, the REAL guards, and the
exchange-side stepped stop and emergency stop. No request ever reaches Binance here."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_redis
from app.api.main import app
from app.core.config import Settings, get_settings
from app.core.secrets import SecretBox
from app.db.models import ExchangeCredential, Order, Position, Signal, TradeEvent
from app.db.session import get_db
from app.domain.enums import PositionStatus, Side, SignalStatus
from app.exchange.binance_account import FuturesAccount
from app.exchange.binance_testnet import (
    BinanceLiveAdapter,
    close_id,
    stepped_stop_id,
    stop_loss_id,
    take_profit_id,
)
from app.exchange.factory import LiveTradingForbidden
from app.exchange.paper import PaperExchangeAdapter
from app.services import auth
from app.services.account import (
    LiveGuard,
    get_or_create_settings,
    load_trading_context,
    realized_pnl_total,
)
from app.services.connections import BINANCE_USDM
from app.services.exchange_sync import emergency_close, sync_positions
from app.services.execution import execute_signal, live_guard_problem
from app.services.ingestion import ingest_message
from app.services.trading_mode import (
    EMERGENCY_QUEUE_KEY,
    ModeRefused,
    TargetResolver,
    live_readiness,
    set_mode,
)
from app.workers.signal_worker import process_message
from tests.helpers import CONTEXT, INGESTION_CONFIG, make_message
from tests.test_binance_testnet import FakeBinance

D = Decimal
PASSWORD = "correct horse battery"
LIVE_SETTINGS = Settings(_env_file=None, live_trading_enabled=True)


class MemoryRedis:
    """The few Redis commands auth, mode and emergency stop use."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.lists: dict[str, list[str]] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.values[key] = str(value)
        return True

    def delete(self, *keys: str) -> int:
        n = 0
        for key in keys:
            n += int(self.values.pop(key, None) is not None)
            n += int(self.sets.pop(key, None) is not None)
        return n

    def incr(self, key: str) -> int:
        self.values[key] = str(int(self.values.get(key, "0")) + 1)
        return int(self.values[key])

    def expire(self, key: str, seconds: int) -> bool:
        return True

    def pipeline(self) -> MemoryRedis:
        return self

    def execute(self) -> list[Any]:
        return []

    def sadd(self, key: str, value: str) -> int:
        self.sets.setdefault(key, set()).add(value)
        return 1

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def srem(self, key: str, value: str) -> int:
        self.sets.get(key, set()).discard(value)
        return 1

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lpop(self, key: str) -> str | None:
        items = self.lists.get(key) or []
        return items.pop(0) if items else None

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        return list(self.lists.get(key, []))


@pytest.fixture
def redis() -> MemoryRedis:
    return MemoryRedis()


@pytest.fixture
def box() -> SecretBox:
    return SecretBox(Fernet.generate_key())


def _connect_key(
    session: Session, box: SecretBox, tenant_id: uuid.UUID, **permissions: bool
) -> None:
    perms = {"futures": True, "withdrawals": False, "ip_restricted": True, **permissions}
    session.add(
        ExchangeCredential(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            exchange=BINANCE_USDM,
            api_key_encrypted=box.encrypt("live-key"),
            api_secret_encrypted=box.encrypt("live-secret"),
            api_key_hint="live…-key",
            permissions=perms,
            verified_at=datetime.now(UTC),
        )
    )
    session.commit()


def _ready(session: Session, redis: MemoryRedis, box: SecretBox, tenant_id: uuid.UUID) -> None:
    auth.set_password(session, redis, tenant_id, PASSWORD)  # type: ignore[arg-type]
    _connect_key(session, box, tenant_id)


# ---- passwords and sessions ------------------------------------------------------------


def test_password_hash_round_trip() -> None:
    stored = auth.hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert auth.verify_password(PASSWORD, stored)
    assert not auth.verify_password("wrong password!", stored)
    assert not auth.verify_password(PASSWORD, "garbage")


def test_short_password_refused(session: Session, tenant) -> None:
    with pytest.raises(ValueError, match="minimal"):
        auth.set_password(session, None, tenant.id, "short")


def test_login_session_logout(session: Session, redis: MemoryRedis, tenant) -> None:
    auth.set_password(session, redis, tenant.id, PASSWORD)  # type: ignore[arg-type]
    token = auth.login(session, redis, tenant.id, PASSWORD, 3600)  # type: ignore[arg-type]
    assert auth.session_tenant(redis, token) == tenant.id  # type: ignore[arg-type]
    auth.logout(redis, token)  # type: ignore[arg-type]
    assert auth.session_tenant(redis, token) is None  # type: ignore[arg-type]


def test_failed_logins_lock_the_tenant(session: Session, redis: MemoryRedis, tenant) -> None:
    auth.set_password(session, redis, tenant.id, PASSWORD)  # type: ignore[arg-type]
    for _ in range(auth.MAX_FAILED_LOGINS):
        with pytest.raises(auth.LoginRefused, match="salah"):
            auth.login(session, redis, tenant.id, "wrong password", 60)  # type: ignore[arg-type]
    with pytest.raises(auth.LoginRefused, match="Terlalu banyak"):
        auth.login(session, redis, tenant.id, PASSWORD, 60)  # type: ignore[arg-type]


def test_new_password_ends_sessions(session: Session, redis: MemoryRedis, tenant) -> None:
    auth.set_password(session, redis, tenant.id, PASSWORD)  # type: ignore[arg-type]
    token = auth.login(session, redis, tenant.id, PASSWORD, 3600)  # type: ignore[arg-type]
    auth.set_password(session, redis, tenant.id, "another long password")  # type: ignore[arg-type]
    assert auth.session_tenant(redis, token) is None  # type: ignore[arg-type]


# ---- API: login and mode -----------------------------------------------------------------


@pytest.fixture
def client(session_factory: sessionmaker[Session], redis: MemoryRedis) -> Iterator[TestClient]:
    def _get_db() -> Iterator[Session]:
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_settings] = lambda: LIVE_SETTINGS
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _h(tenant) -> dict[str, str]:
    return {"X-Tenant-ID": str(tenant.id)}


def test_without_password_dashboard_works_as_before(client: TestClient, tenant) -> None:
    assert client.get("/api/v1/summary", headers=_h(tenant)).status_code == 200
    status = client.get("/api/v1/auth/status", headers=_h(tenant)).json()
    assert status == {"password_set": False, "logged_in": False}
    refused = client.post("/api/v1/auth/login", json={"tenant_id": str(tenant.id), "password": "x"})
    assert refused.status_code == 409 and "set-password" in refused.json()["detail"]


def test_password_makes_login_required(
    client: TestClient, session: Session, redis: MemoryRedis, tenant, other_tenant
) -> None:
    auth.set_password(session, redis, tenant.id, PASSWORD)  # type: ignore[arg-type]
    session.commit()
    assert client.get("/api/v1/summary", headers=_h(tenant)).status_code == 401

    bad = client.post(
        "/api/v1/auth/login", json={"tenant_id": str(tenant.id), "password": "wrong one"}
    )
    assert bad.status_code == 401
    ok = client.post("/api/v1/auth/login", json={"tenant_id": str(tenant.id), "password": PASSWORD})
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert client.get("/api/v1/summary", headers=_h(tenant)).status_code == 200

    client.post("/api/v1/auth/logout")
    assert client.get("/api/v1/summary", headers=_h(tenant)).status_code == 401
    # Another tenant without a password is unaffected.
    assert client.get("/api/v1/summary", headers=_h(other_tenant)).status_code == 200


def test_mode_lists_what_blocks_real(client: TestClient, tenant) -> None:
    body = client.get("/api/v1/trading/mode", headers=_h(tenant)).json()
    assert body["mode"] == "PAPER" and body["live_ready"] is False
    assert body["live_allowed_on_server"] is True
    text = " ".join(body["live_problems"])
    assert "set-password" in text and "Koneksi" in text
    refused = client.put("/api/v1/trading/mode", headers=_h(tenant), json={"mode": "REAL"})
    assert refused.status_code == 409


def test_switch_to_real_needs_confirmation_and_password(
    client: TestClient, session: Session, redis: MemoryRedis, box: SecretBox, tenant
) -> None:
    headers = _h(tenant)
    _ready(session, redis, box, tenant.id)
    session.commit()
    client.post(
        "/api/v1/auth/login", json={"tenant_id": headers["X-Tenant-ID"], "password": PASSWORD}
    )
    assert client.get("/api/v1/trading/mode", headers=headers).json()["live_ready"] is True

    for body in (
        {"mode": "REAL"},
        {"mode": "REAL", "confirm": "real", "password": PASSWORD},
        {"mode": "REAL", "confirm": "REAL", "password": "wrong password"},
    ):
        assert client.put("/api/v1/trading/mode", headers=headers, json=body).status_code == 409

    ok = client.put(
        "/api/v1/trading/mode",
        headers=headers,
        json={"mode": "REAL", "confirm": "REAL", "password": PASSWORD},
    )
    assert ok.status_code == 200 and ok.json()["mode"] == "REAL"
    session.expire_all()
    changed = session.scalars(
        select(TradeEvent.payload).where(TradeEvent.to_state == "MODE_CHANGED")
    ).all()
    assert changed == [{"execution_mode": ["PAPER", "REAL"]}]
    session.rollback()  # the test database has a single connection

    # The emergency stop goes back to PAPER at once and queues the close.
    stop = client.post("/api/v1/trading/emergency-stop", headers=headers)
    assert stop.status_code == 200
    assert stop.json()["mode"] == "PAPER" and stop.json()["emergency_pending"] is True
    assert redis.lists[EMERGENCY_QUEUE_KEY] == [headers["X-Tenant-ID"]]


def test_mode_is_not_a_settings_field(client: TestClient, tenant) -> None:
    put = client.put("/api/v1/settings", headers=_h(tenant), json={"execution_mode": "REAL"})
    assert put.status_code == 422


def test_real_refused_when_server_permission_off(
    session: Session, redis: MemoryRedis, box: SecretBox, tenant
) -> None:
    _ready(session, redis, box, tenant.id)
    off = Settings(_env_file=None)
    assert any("live on" in p for p in live_readiness(session, tenant.id, off))
    with pytest.raises(ModeRefused):
        set_mode(session, redis, tenant.id, off, "REAL", confirm="REAL", password=PASSWORD)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("permissions", "expected"),
    [({"withdrawals": True}, "Withdraw"), ({"futures": False}, "Futures")],
)
def test_real_refused_for_unsafe_key(
    session: Session,
    redis: MemoryRedis,
    box: SecretBox,
    tenant,
    permissions: dict[str, bool],
    expected: str,
) -> None:
    auth.set_password(session, redis, tenant.id, PASSWORD)  # type: ignore[arg-type]
    _connect_key(session, box, tenant.id, **permissions)
    problems = live_readiness(session, tenant.id, LIVE_SETTINGS)
    assert any(expected in p for p in problems)


def test_testnet_needs_a_server_key(session: Session, redis: MemoryRedis, tenant) -> None:
    with pytest.raises(ModeRefused, match="Testnet"):
        set_mode(session, redis, tenant.id, LIVE_SETTINGS, "TESTNET")  # type: ignore[arg-type]


# ---- REAL guards ----------------------------------------------------------------------------


GUARD = LiveGuard(
    max_margin_usdt=D("20"),
    daily_loss_limit_usdt=D("50"),
    max_open_positions=2,
    realized_today=D("0"),
    open_positions=0,
)
REAL_CONTEXT = replace(CONTEXT, mode="REAL", live_guard=GUARD)


def test_live_guard_problems() -> None:
    assert live_guard_problem(REAL_CONTEXT, D("20")) is None
    assert live_guard_problem(CONTEXT, D("1"))[0] == "LIVE_NOT_READY"  # type: ignore[index]
    assert live_guard_problem(REAL_CONTEXT, D("20.01"))[0] == "LIVE_MARGIN_CAP"  # type: ignore[index]
    lost = replace(REAL_CONTEXT, live_guard=replace(GUARD, realized_today=D("-50")))
    assert live_guard_problem(lost, D("1"))[0] == "DAILY_LOSS_LIMIT"  # type: ignore[index]
    full = replace(REAL_CONTEXT, live_guard=replace(GUARD, open_positions=2))
    assert live_guard_problem(full, D("1"))[0] == "MAX_OPEN_POSITIONS"  # type: ignore[index]


class FakeLive(PaperExchangeAdapter):
    """A live adapter that fills like paper: nothing leaves the process."""

    name = "binance-live"
    is_live = True


def _signal(session: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    result = ingest_message(session, make_message(tenant_id), INGESTION_CONFIG)
    session.commit()
    assert result.signal_id is not None
    return result.signal_id


def test_real_entry_is_marked_live_and_kept_out_of_paper(session: Session, tenant) -> None:
    context = replace(REAL_CONTEXT, limits=replace(CONTEXT.limits, sizing_mode="FIXED_MARGIN"))
    order = execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=_signal(session, tenant.id),
        adapter=FakeLive(instant_fill=True),
        context=replace(context, limits=replace(context.limits, fixed_margin_usdt=D("10"))),
    )
    assert order is not None and order.is_paper is False and order.exchange == "binance-live"
    position = session.scalar(select(Position))
    assert position is not None and position.is_live is True
    position.realized_pnl = D("-5")
    session.commit()
    assert realized_pnl_total(session, tenant.id) == 0
    assert realized_pnl_total(session, tenant.id, live=True) == D("-5")


def test_real_entry_above_margin_cap_is_refused(session: Session, tenant) -> None:
    tight = replace(REAL_CONTEXT, live_guard=replace(GUARD, max_margin_usdt=D("1")))
    signal_id = _signal(session, tenant.id)
    order = execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=signal_id,
        adapter=FakeLive(instant_fill=True),
        context=tight,
    )
    assert order is None
    signal = session.get(Signal, signal_id)
    assert signal is not None and signal.status == SignalStatus.FAILED
    assert session.scalar(select(Order)) is None


def test_live_adapter_with_paper_context_never_trades(session: Session, tenant) -> None:
    with pytest.raises(LiveTradingForbidden):
        execute_signal(
            session,
            tenant_id=tenant.id,
            signal_id=_signal(session, tenant.id),
            adapter=FakeLive(instant_fill=True),
            context=CONTEXT,
        )
    assert session.scalar(select(Order)) is None


# ---- resolver and worker ---------------------------------------------------------------------


class FakeAccountClient:
    def __init__(self, api_key: str, api_secret: str) -> None:
        assert (api_key, api_secret) == ("live-key", "live-secret")

    def __enter__(self) -> FakeAccountClient:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def account(self) -> FuturesAccount:
        return FuturesAccount(
            wallet_balance=D("500"),
            unrealized_pnl=D("0"),
            margin_balance=D("500"),
            available_balance=D("450"),
        )


def test_resolver_real_uses_the_binance_balance(
    session: Session, redis: MemoryRedis, box: SecretBox, tenant
) -> None:
    _ready(session, redis, box, tenant.id)
    get_or_create_settings(session, tenant.id, LIVE_SETTINGS).execution_mode = "REAL"
    session.commit()
    built: list[tuple[str, str]] = []

    def live_factory(key: str, secret: str) -> FakeLive:
        built.append((key, secret))
        return FakeLive(instant_fill=True)

    resolver = TargetResolver(
        LIVE_SETTINGS,
        box,
        live_adapter_factory=live_factory,
        account_client_factory=FakeAccountClient,  # type: ignore[arg-type]
    )
    target = resolver(session, tenant.id)
    assert target.mode == "REAL" and target.adapter.is_live
    assert (target.live_balance, target.live_available) == (D("500"), D("450"))
    assert built == [("live-key", "live-secret")]
    context = load_trading_context(
        session, tenant.id, LIVE_SETTINGS, live_balance=D("500"), live_available=D("450")
    )
    assert context.mode == "REAL" and context.live_guard is not None
    assert context.limits.enforce is True

    # Server permission withdrawn: the next signal is refused before any order.
    with pytest.raises(LiveTradingForbidden):
        TargetResolver(Settings(_env_file=None), box)(session, tenant.id)


def test_worker_fails_signal_when_real_not_ready(
    session: Session, session_factory: sessionmaker[Session], box: SecretBox, tenant
) -> None:
    get_or_create_settings(session, tenant.id, LIVE_SETTINGS).execution_mode = "REAL"
    session.commit()
    process_message(
        session_factory, make_message(tenant.id), TargetResolver(LIVE_SETTINGS, box), LIVE_SETTINGS
    )
    session.expire_all()
    signal = session.scalar(select(Signal))
    assert signal is not None and signal.status == SignalStatus.FAILED
    assert session.scalar(select(Order)) is None
    reason = session.scalars(
        select(TradeEvent.payload).where(TradeEvent.to_state == SignalStatus.FAILED)
    ).all()
    assert reason[-1]["code"] == "LIVE_NOT_READY"


# ---- exchange side: stepped stop and emergency stop ---------------------------------------------


class FakeLiveBinance(FakeBinance):
    """FakeBinance plus MARKET orders, filled at market_price."""

    market_price = "66500"

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/fapi/v1/order":
            params = dict(httpx.QueryParams(request.url.query.decode()))
            if params.get("type") == "MARKET":
                cid = params["newClientOrderId"]
                self.requests.append((request.method, request.url.path, params, request.headers))
                self.orders[cid] = {
                    "orderId": next(self._ids),
                    "clientOrderId": cid,
                    "symbol": params["symbol"],
                    "status": "FILLED",
                    "origQty": params["quantity"],
                    "executedQty": params["quantity"],
                    "avgPrice": self.market_price,
                    "reduceOnly": params["reduceOnly"],
                }
                return httpx.Response(200, json=self.orders[cid])
        return super().handle(request)


def _live_adapter(fake: FakeBinance) -> BinanceLiveAdapter:
    base = "https://fapi.binance.com"
    client = httpx.Client(base_url=base, transport=fake.transport())
    return BinanceLiveAdapter("k", "s", base, client=client)


def _live_position(session: Session, tenant_id: uuid.UUID, adapter: BinanceLiveAdapter) -> Order:
    settings = get_or_create_settings(session, tenant_id, LIVE_SETTINGS)
    settings.step_stop_after_tp = True
    session.commit()
    order = execute_signal(
        session,
        tenant_id=tenant_id,
        signal_id=_signal(session, tenant_id),
        adapter=adapter,
        context=replace(REAL_CONTEXT, live_guard=replace(GUARD, max_margin_usdt=D("100000"))),
    )
    assert order is not None
    return order


def _reload(session: Session) -> Position:
    session.expire_all()
    position = session.scalar(select(Position))
    assert position is not None
    session.expunge(position)
    session.rollback()
    return position


def test_exchange_breakeven_replaces_the_stop_order(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    fake = FakeLiveBinance()
    adapter = _live_adapter(fake)
    order = _live_position(session, tenant.id, adapter)
    cid = order.client_order_id
    sync_positions(session_factory, adapter)
    assert stop_loss_id(cid) in fake.algos

    fake.trigger(take_profit_id(cid, 0), price="66000", quantity="0.04")
    sync_positions(session_factory, adapter)
    position = _reload(session)
    assert position.is_live and position.take_profits_hit == 1
    assert position.stop_loss == position.entry_price
    assert fake.algos[stop_loss_id(cid)]["algoStatus"] == "CANCELED"
    be = fake.algos[stepped_stop_id(cid, 1)]
    assert D(be["triggerPrice"]) == D("65250") and be["closePosition"] == "true"

    # A second pass does not move it again.
    sync_positions(session_factory, adapter)
    assert len([p for p in fake.posted("/fapi/v1/algoOrder") if p["type"] == "STOP_MARKET"]) == 2

    fake.trigger(stepped_stop_id(cid, 1), price="65250", quantity="0.04")
    sync_positions(session_factory, adapter)
    position = _reload(session)
    assert position.status == PositionStatus.CLOSED and position.close_reason == "BREAKEVEN"


def _three_target_position(
    session: Session, tenant_id: uuid.UUID, adapter: BinanceLiveAdapter, factory: sessionmaker
) -> str:
    """A live position with three targets, protected on the (fake) exchange."""
    order = _live_position(session, tenant_id, adapter)
    cid = order.client_order_id
    position = session.scalar(select(Position))
    assert position is not None
    position.take_profits = ["66000", "67000", "68000"]
    session.commit()
    sync_positions(factory, adapter)
    return cid


def test_exchange_stop_steps_to_tp1_after_tp2(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    fake = FakeLiveBinance()
    adapter = _live_adapter(fake)
    cid = _three_target_position(session, tenant.id, adapter, session_factory)
    quantity = fake.algos[take_profit_id(cid, 0)]["quantity"]

    fake.trigger(take_profit_id(cid, 0), price="66000", quantity=quantity)
    sync_positions(session_factory, adapter)
    fake.trigger(take_profit_id(cid, 1), price="67000", quantity=quantity)
    sync_positions(session_factory, adapter)
    position = _reload(session)
    assert position.stop_loss == D("66000") and position.take_profits_hit == 2
    assert fake.algos[stepped_stop_id(cid, 1)]["algoStatus"] == "CANCELED"
    assert D(fake.algos[stepped_stop_id(cid, 2)]["triggerPrice"]) == D("66000")

    left = str(position.remaining_quantity)
    fake.trigger(stepped_stop_id(cid, 2), price="66000", quantity=left)
    sync_positions(session_factory, adapter)
    position = _reload(session)
    assert position.status == PositionStatus.CLOSED
    assert position.close_reason == "TRAILING_STOP" and position.remaining_quantity == 0


def test_exchange_closes_at_market_when_price_already_passed_the_new_stop(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    class PassedStop(FakeLiveBinance):
        market_price = "65200"

        def handle(self, request: httpx.Request) -> httpx.Response:
            params = dict(httpx.QueryParams(request.url.query.decode()))
            if request.method == "POST" and params.get("clientAlgoId", "").endswith("-be"):
                return self._error(-2021, "Order would immediately trigger.")
            return super().handle(request)

    fake = PassedStop()
    adapter = _live_adapter(fake)
    cid = _three_target_position(session, tenant.id, adapter, session_factory)
    quantity = fake.algos[take_profit_id(cid, 0)]["quantity"]
    fake.trigger(take_profit_id(cid, 0), price="66000", quantity=quantity)
    sync_positions(session_factory, adapter)

    position = _reload(session)
    assert position.status == PositionStatus.CLOSED and position.close_reason == "BREAKEVEN"
    assert position.remaining_quantity == 0
    assert fake.orders[close_id(cid)]["reduceOnly"] == "true"
    # Nothing is left working on the exchange.
    assert all(a["algoStatus"] != "NEW" for a in fake.algos.values())


def test_exchange_step_is_idempotent_after_a_lost_commit(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    fake = FakeLiveBinance()
    adapter = _live_adapter(fake)
    cid = _three_target_position(session, tenant.id, adapter, session_factory)
    quantity = fake.algos[take_profit_id(cid, 0)]["quantity"]
    fake.trigger(take_profit_id(cid, 0), price="66000", quantity=quantity)
    # The previous pass placed the new stop but died before saving.
    adapter.place_stop_loss(cid, "BTCUSDT", Side.LONG, D("65250"), algo_id=stepped_stop_id(cid, 1))
    before = len(fake.posted("/fapi/v1/algoOrder"))
    sync_positions(session_factory, adapter)
    assert len(fake.posted("/fapi/v1/algoOrder")) == before
    assert _reload(session).stop_loss == D("65250")


def test_emergency_close_cancels_protection_and_closes_at_market(
    session: Session, session_factory: sessionmaker[Session], tenant
) -> None:
    tenant_id = tenant.id
    fake = FakeLiveBinance()
    adapter = _live_adapter(fake)
    order = _live_position(session, tenant_id, adapter)
    cid = order.client_order_id
    sync_positions(session_factory, adapter)

    assert emergency_close(session_factory, adapter, tenant_id) == 1
    position = _reload(session)
    assert position.status == PositionStatus.CLOSED
    assert position.close_reason == "MANUAL_CLOSE"
    assert position.realized_pnl == (D("66500") - position.entry_price) * position.quantity
    assert fake.algos[stop_loss_id(cid)]["algoStatus"] == "CANCELED"
    close = fake.orders[close_id(cid)]
    assert close["reduceOnly"] == "true"
    # Repeating it changes nothing and sends no second close.
    assert emergency_close(session_factory, adapter, tenant_id) == 0
    assert len([p for p in fake.posted("/fapi/v1/order") if p.get("type") == "MARKET"]) == 1
