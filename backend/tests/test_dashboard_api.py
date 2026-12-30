import asyncio
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import app
from app.api.routes.dashboard import get_redis
from app.core.status import LISTENER_HEARTBEAT_KEY, MONITOR_HEARTBEAT_KEY, seen_chats_key
from app.db.models import Position, Tenant
from app.db.session import get_db
from app.exchange.paper import PaperExchangeAdapter
from app.services.execution import execute_signal
from app.services.ingestion import ingest_message
from app.services.positions import apply_mark_price
from app.telegram.forwarder import ChatSightings
from tests.helpers import CHAT_ID, CONTEXT, INGESTION_CONFIG, VALID_LONG, make_message

D = Decimal


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, name: str, key: str, value: str) -> int:
        self.hashes.setdefault(name, {})[key] = value
        return 1

    async def expire(self, name: str, time: int) -> bool:
        return True


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def client(session_factory: sessionmaker[Session], redis: FakeRedis) -> Iterator[TestClient]:
    def _get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_redis] = lambda: redis
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _headers(tenant: Tenant) -> dict[str, str]:
    return {"X-Tenant-ID": str(tenant.id)}


def _open_position(session: Session, tenant: Tenant, message_id: str = "1") -> Position:
    # Vary the text per message so the duplicate-content guard does not reject it.
    text = VALID_LONG.replace("Leverage: 10x", f"Leverage: {9 + int(message_id)}x")
    result = ingest_message(
        session, make_message(tenant.id, text=text, message_id=message_id), INGESTION_CONFIG
    )
    session.commit()
    execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=result.signal_id,  # type: ignore[arg-type]
        adapter=PaperExchangeAdapter(instant_fill=True),
        context=CONTEXT,
    )
    position = session.scalar(select(Position).where(Position.signal_id == result.signal_id))
    assert position is not None
    return position


def test_summary_with_open_and_closed_trades(
    client: TestClient, session: Session, tenant: Tenant, redis: FakeRedis
) -> None:
    position = _open_position(session, tenant)
    apply_mark_price(session, position, D("66000"))  # TP1: +30 realized, 0.04 left
    session.commit()
    redis.values[MONITOR_HEARTBEAT_KEY] = datetime.now(UTC).isoformat()
    redis.values[LISTENER_HEARTBEAT_KEY] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    body = client.get("/api/v1/summary", headers=_headers(tenant)).json()
    [position_out] = client.get("/api/v1/positions?status=OPEN", headers=_headers(tenant)).json()
    # ROE: unrealized 30 on the 261 margin still held; realized 30 on the 522 initial margin.
    assert D(position_out["unrealized_pnl_pct"]) == D("11.49")
    assert D(position_out["realized_pnl_pct"]) == D("5.75")
    assert body["paper_trading_enabled"] is True and body["live_trading_enabled"] is False
    assert D(body["starting_balance"]) == D("10000")
    assert D(body["realized_pnl"]) == D("30")
    assert D(body["balance"]) == D("10030")
    # Unrealized on the 0.04 left at mark 66000: (66000 - 65250) * 0.04 = 30.
    assert D(body["unrealized_pnl"]) == D("30")
    assert D(body["equity"]) == D("10060")
    assert D(body["realized_pnl_pct"]) == D("0.30")  # 30 of the 10000 starting balance
    assert D(body["unrealized_pnl_pct"]) == D("0.30")  # 30 of the 10030 balance
    assert D(body["equity_change_pct"]) == D("0.60")  # 10060 vs 10000
    assert D(body["margin_in_use"]) == D("261")  # 0.04 * 65250 / 10
    assert body["open_positions"] == 1 and body["closed_positions"] == 0
    assert body["win_rate_pct"] is None
    assert body["signals_24h"] == {"EXECUTED": 1}
    assert body["components"]["position_monitor"]["online"] is True
    assert body["components"]["telegram_listener"]["online"] is False


def test_positions_filtered_by_status(client: TestClient, session: Session, tenant: Tenant) -> None:
    headers = _headers(tenant)
    open_id = _open_position(session, tenant, "1").id
    closed_one = _open_position(session, tenant, "2")
    closed_id = closed_one.id
    apply_mark_price(session, closed_one, D("63000"))
    session.commit()  # tests share one SQLite connection: no transaction may stay open

    opened = client.get("/api/v1/positions?status=OPEN", headers=headers).json()
    assert [p["id"] for p in opened] == [str(open_id)]
    history = client.get("/api/v1/positions?status=CLOSED", headers=headers).json()
    assert [p["close_reason"] for p in history] == ["STOP_LOSS"]
    assert D(history[0]["realized_pnl"]) == D("-100")
    assert history[0]["unrealized_pnl"] is None

    detail = client.get(f"/api/v1/positions/{closed_id}", headers=headers).json()
    assert [e["to_state"] for e in detail["events"]] == ["OPEN", "CLOSED"]


def test_settings_read_update_and_audit(client: TestClient, tenant: Tenant) -> None:
    headers = _headers(tenant)
    current = client.get("/api/v1/settings", headers=headers).json()
    assert current["max_leverage"] == 20 and current["live_trading_enabled"] is False

    updated = client.put(
        "/api/v1/settings",
        headers=headers,
        json={"max_leverage": 40, "risk_per_trade_pct": "0.5", "allowed_symbols": ["solusdt "]},
    ).json()
    assert updated["max_leverage"] == 40
    assert D(updated["risk_per_trade_pct"]) == D("0.5")
    assert updated["allowed_symbols"] == ["SOLUSDT"]

    [change] = client.get("/api/v1/settings/history", headers=headers).json()
    assert change["payload"]["max_leverage"] == [20, 40]


@pytest.mark.parametrize(
    "body",
    [
        {"live_trading_enabled": True},  # not a setting: refused outright
        {"paper_trading_enabled": False},
        {"max_leverage": 200},
        {"risk_per_trade_pct": "150"},  # more than the whole balance
        {"max_stop_loss_distance_pct": "100"},
        {"max_signal_age_seconds": 5},
        {"default_leverage": 30},  # above the current max of 20
        {"allowed_symbols": ["BTCUSD"]},
        {"paper_starting_balance": "-5"},
    ],
)
def test_settings_validation(client: TestClient, tenant: Tenant, body: dict) -> None:
    response = client.put("/api/v1/settings", headers=_headers(tenant), json=body)
    assert response.status_code == 422
    assert client.get("/api/v1/settings", headers=_headers(tenant)).json()["max_leverage"] == 20


def test_new_settings_apply_to_trading_context(
    client: TestClient, session: Session, tenant: Tenant
) -> None:
    from app.core.config import Settings
    from app.services.account import load_trading_context

    client.put(
        "/api/v1/settings",
        headers=_headers(tenant),
        json={"max_leverage": 40, "paper_starting_balance": "5000"},
    )
    context = load_trading_context(session, tenant.id, Settings(_env_file=None))
    assert context.limits.max_leverage == 40
    assert context.balance == D("5000")


def test_sources_crud_and_scoping(client: TestClient, tenant: Tenant, other_tenant: Tenant) -> None:
    headers = _headers(tenant)
    created = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"external_chat_id": "-1001923416377", "name": "SOL group"},
    )
    assert created.status_code == 201
    source_id = created.json()["id"]
    duplicate = client.post(
        "/api/v1/sources",
        headers=headers,
        json={"external_chat_id": "-1001923416377", "name": "again"},
    )
    assert duplicate.status_code == 409
    bad = client.post(
        "/api/v1/sources", headers=headers, json={"external_chat_id": "abc", "name": "x"}
    )
    assert bad.status_code == 422

    toggled = client.patch(
        f"/api/v1/sources/{source_id}", headers=headers, json={"enabled": False}
    ).json()
    assert toggled["enabled"] is False
    ids = [s["external_chat_id"] for s in client.get("/api/v1/sources", headers=headers).json()]
    assert ids == [CHAT_ID, "-1001923416377"]

    other = _headers(other_tenant)
    assert (
        client.patch(
            f"/api/v1/sources/{source_id}", headers=other, json={"enabled": True}
        ).status_code
        == 404
    )


def test_candidates_exclude_known_sources(
    client: TestClient, tenant: Tenant, redis: FakeRedis
) -> None:
    sightings = ChatSightings(redis, tenant.id)
    asyncio.run(sightings.note(-100555, "New group"))
    asyncio.run(sightings.note(int(CHAT_ID), "Already trusted"))
    # Rate-limited: a second note within a minute is not written.
    assert asyncio.run(sightings.note(-100555, "New group")) is False

    candidates = client.get("/api/v1/sources/candidates", headers=_headers(tenant)).json()
    assert [(c["chat_id"], c["title"]) for c in candidates] == [("-100555", "New group")]
    assert json.loads(redis.hashes[seen_chats_key(tenant.id)]["-100555"])["title"] == "New group"


def test_dashboard_endpoints_need_a_tenant(client: TestClient) -> None:
    for path in ("/api/v1/summary", "/api/v1/positions", "/api/v1/settings", "/api/v1/sources"):
        assert client.get(path, headers={"X-Tenant-ID": str(uuid.uuid4())}).status_code == 404


def test_risky_but_valid_settings_are_accepted(client: TestClient, tenant: Tenant) -> None:
    """The trader picks the style: high risk is allowed (the dashboard warns, not blocks)."""
    body = {"risk_per_trade_pct": "10", "max_leverage": 125, "max_stop_loss_distance_pct": "60"}
    response = client.put("/api/v1/settings", headers=_headers(tenant), json=body)
    assert response.status_code == 200
    saved = response.json()
    assert D(saved["risk_per_trade_pct"]) == D("10")
    assert saved["max_leverage"] == 125
    assert saved["live_trading_enabled"] is False


def test_evaluation_mode_setting_and_group_performance(
    client: TestClient, session: Session, tenant: Tenant
) -> None:
    headers = _headers(tenant)
    saved = client.put(
        "/api/v1/settings", headers=headers, json={"enforce_risk_limits": False}
    ).json()
    assert saved["enforce_risk_limits"] is False and saved["live_trading_enabled"] is False

    winner = _open_position(session, tenant, "1")
    winner_id = winner.id
    apply_mark_price(session, winner, D("67000"))  # both targets: +100 on 100 risked = +1R
    loser = _open_position(session, tenant, "2")
    apply_mark_price(session, loser, D("63000"))  # stop: -1R
    session.commit()

    [group] = client.get("/api/v1/sources/performance", headers=headers).json()
    assert group["name"] == "Test group"
    assert group["signals"] == 2 and group["executed"] == 2 and group["invalid_signals"] == 0
    assert group["closed_trades"] == 2 and group["wins"] == 1 and group["losses"] == 1
    assert D(group["win_rate_pct"]) == D("50.00")
    assert D(group["realized_pnl"]) == D("0")  # +100 and -100
    assert D(group["avg_r"]) == D("0.00")  # +1.00R (100 / 100 risk) and -1.00R
    assert group["stop_loss_closes"] == 1 and group["take_profit_closes"] == 1

    history = client.get("/api/v1/positions?status=CLOSED", headers=headers).json()
    assert {p["source_name"] for p in history} == {"Test group"}
    assert {D(p["r_multiple"]) for p in history} == {D("1.00"), D("-1.00")}
    detail = client.get(f"/api/v1/positions/{winner_id}", headers=headers).json()
    assert detail["source_name"] == "Test group"

    signals = client.get("/api/v1/signals", headers=headers).json()
    assert {s["source_name"] for s in signals} == {"Test group"}


def test_broken_signals_count_against_the_group_but_noise_does_not(
    client: TestClient, session: Session, tenant: Tenant
) -> None:
    noise = "#ARB/USDT\n\nTarget Tuch 4 \u2705\n\nProfit: 56.1637%"  # result announcement
    broken = "#BTCUSDT LONG\nEntry: 65000\nSL: 66000\nTP: 67000"  # stop on the wrong side
    for i, text in enumerate([noise, broken]):
        ingest_message(
            session, make_message(tenant.id, text=text, message_id=f"n{i}"), INGESTION_CONFIG
        )
    session.commit()
    [group] = client.get("/api/v1/sources/performance", headers=_headers(tenant)).json()
    assert group["messages"] == 2 and group["non_signals"] == 1
    assert group["signals"] == 1 and group["invalid_signals"] == 1
    assert D(group["invalid_pct"]) == D("100.00")
    assert group["rejection_reasons"] == {"STOP_LOSS_WRONG_SIDE": 1}


def test_forex_messages_are_not_signals(
    client: TestClient, session: Session, tenant: Tenant
) -> None:
    ingest_message(
        session, make_message(tenant.id, text="EURUSD BUY 1.08", message_id="9"), INGESTION_CONFIG
    )
    session.commit()
    [group] = client.get("/api/v1/sources/performance", headers=_headers(tenant)).json()
    assert group["non_signals"] == 1 and group["signals"] == 0
    assert group["invalid_signals"] == 0 and group["rejection_reasons"] == {}


def test_limit_blocks_are_not_the_groups_fault(
    client: TestClient, session: Session, tenant: Tenant
) -> None:
    from dataclasses import replace

    strict = replace(INGESTION_CONFIG, limits=replace(INGESTION_CONFIG.limits, max_leverage=5))
    ingest_message(session, make_message(tenant.id, message_id="lev"), strict)  # 10x > 5x
    session.commit()
    [group] = client.get("/api/v1/sources/performance", headers=_headers(tenant)).json()
    assert group["signals"] == 1
    assert group["blocked_by_limits"] == 1 and group["invalid_signals"] == 0


def test_fixed_margin_sizing_setting(client: TestClient, tenant: Tenant) -> None:
    headers = _headers(tenant)
    default = client.get("/api/v1/settings", headers=headers).json()
    assert default["position_sizing"] == "RISK" and D(default["fixed_margin_usdt"]) == D("10")
    saved = client.put(
        "/api/v1/settings",
        headers=headers,
        json={"position_sizing": "FIXED_MARGIN", "fixed_margin_usdt": "25"},
    ).json()
    assert saved["position_sizing"] == "FIXED_MARGIN" and D(saved["fixed_margin_usdt"]) == D("25")
    for bad in ({"position_sizing": "ALL_IN"}, {"fixed_margin_usdt": "0"}):
        assert client.put("/api/v1/settings", headers=headers, json=bad).status_code == 422


def test_default_stop_loss_setting(client: TestClient, tenant: Tenant) -> None:
    headers = _headers(tenant)
    default = client.get("/api/v1/settings", headers=headers).json()
    assert default["default_stop_loss_enabled"] is False
    assert D(default["default_stop_loss_pct"]) == D("5")
    saved = client.put(
        "/api/v1/settings",
        headers=headers,
        json={"default_stop_loss_enabled": True, "default_stop_loss_pct": "3"},
    ).json()
    assert saved["default_stop_loss_enabled"] is True
    assert D(saved["default_stop_loss_pct"]) == D("3")
    for bad in ({"default_stop_loss_pct": "0"}, {"default_stop_loss_pct": "100"}):
        assert client.put("/api/v1/settings", headers=headers, json=bad).status_code == 422


def test_step_stop_setting(client: TestClient, tenant: Tenant) -> None:
    headers = _headers(tenant)
    default = client.get("/api/v1/settings", headers=headers).json()
    assert default["step_stop_after_tp"] is True
    saved = client.put(
        "/api/v1/settings", headers=headers, json={"step_stop_after_tp": False}
    ).json()
    assert saved["step_stop_after_tp"] is False
    bad = {"step_stop_after_tp": "maybe"}
    assert client.put("/api/v1/settings", headers=headers, json=bad).status_code == 422


def test_waiting_entries_are_listed_per_tenant(
    client: TestClient, session: Session, tenant: Tenant, other_tenant: Tenant
) -> None:
    result = ingest_message(session, make_message(tenant.id), INGESTION_CONFIG)
    session.commit()
    execute_signal(
        session,
        tenant_id=tenant.id,
        signal_id=result.signal_id,  # type: ignore[arg-type]
        adapter=PaperExchangeAdapter(),
        context=CONTEXT,
    )
    [entry] = client.get("/api/v1/entries/waiting", headers=_headers(tenant)).json()
    assert entry["symbol"] == "BTCUSDT" and D(entry["price"]) == D("65500")
    assert D(entry["entry_low"]) == D("65000") and entry["is_live"] is False
    assert client.get("/api/v1/entries/waiting", headers=_headers(other_tenant)).json() == []
