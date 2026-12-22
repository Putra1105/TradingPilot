import hashlib
import hmac
import json
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from telethon import errors
from telethon.tl.types.auth import SentCodeTypeApp

from app.api.main import app
from app.api.routes.connections import get_binance_client_factory, get_telegram_client_factory
from app.api.routes.dashboard import get_redis
from app.core.config import Settings, get_settings
from app.core.secrets import SecretBox, SecretsUnavailable, get_secret_box, make_secret_box, mask
from app.core.status import LISTENER_HEARTBEAT_KEY, LISTENER_STATE_KEY
from app.db.models import ExchangeCredential, TelegramAccount, Tenant, TradeEvent
from app.db.session import get_db
from app.exchange.binance_account import (
    FUTURES_URL,
    SPOT_URL,
    AssetBalance,
    BinanceAccountClient,
    BinanceApiError,
    FuturesAccount,
    KeyPermissions,
    LivePosition,
)
from app.telegram.client import resolve_login
from app.telegram.web_login import login_key, normalize_phone

D = Decimal
API_KEY = "A" * 60 + "kEy1"
API_SECRET = "S" * 60 + "sEc2"
API_HASH = "0123456789abcdef0123456789abcdef"


# -- secrets -------------------------------------------------------------------------------


def test_secret_box_round_trip_and_wrong_key() -> None:
    box = SecretBox(Fernet.generate_key())
    token = box.encrypt("hello")
    assert "hello" not in token
    assert box.decrypt(token) == "hello"
    with pytest.raises(SecretsUnavailable):
        SecretBox(Fernet.generate_key()).decrypt(token)


def test_key_file_is_created_once_and_reused(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = Settings(_env_file=None, secrets_key_file=str(tmp_path / "s" / "secrets.key"))
    first = make_secret_box(settings)
    token = first.encrypt("x")
    assert make_secret_box(settings).decrypt(token) == "x"
    if os.name == "posix":
        assert (tmp_path / "s" / "secrets.key").stat().st_mode & 0o077 == 0


def test_mask_hides_the_middle() -> None:
    assert mask(API_KEY) == "AAAA…kEy1"


# -- Binance client ------------------------------------------------------------------------


def _binance_transport(responses: dict[str, Any], seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = responses[request.url.path]
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def _client(responses: dict[str, Any], seen: list[httpx.Request]) -> BinanceAccountClient:
    transport = _binance_transport(responses, seen)
    return BinanceAccountClient(
        API_KEY,
        API_SECRET,
        futures=httpx.Client(base_url=FUTURES_URL, transport=transport),
        spot=httpx.Client(base_url=SPOT_URL, transport=transport),
    )


ACCOUNT = {
    "totalWalletBalance": "103.50000000",
    "totalUnrealizedProfit": "-1.25",
    "totalMarginBalance": "102.25",
    "availableBalance": "90.1",
    "assets": [
        {
            "asset": "USDT",
            "walletBalance": "103.5",
            "unrealizedProfit": "-1.25",
            "marginBalance": "102.25",
            "availableBalance": "90.1",
        },
        {"asset": "BNB", "walletBalance": "0", "marginBalance": "0"},
    ],
}
POSITIONS = [
    {
        "symbol": "SOLUSDT",
        "positionAmt": "-2.0",
        "entryPrice": "150.5",
        "markPrice": "151",
        "unRealizedProfit": "-1",
        "leverage": "10",
        "liquidationPrice": "165.2",
        "marginType": "cross",
        "positionSide": "BOTH",
    },
    {"symbol": "BTCUSDT", "positionAmt": "0", "positionSide": "BOTH"},
]


def test_signed_read_only_requests_and_parsing() -> None:
    seen: list[httpx.Request] = []
    client = _client(
        {
            "/fapi/v1/time": {"serverTime": 1_700_000_000_000},
            "/fapi/v3/account": ACCOUNT,
            "/fapi/v2/positionRisk": POSITIONS,
        },
        seen,
    )
    snapshot = client.snapshot()

    assert snapshot.wallet_balance == D("103.5")
    assert [a.asset for a in snapshot.assets] == ["USDT"]
    [position] = snapshot.positions
    assert (position.symbol, position.side, position.quantity) == ("SOLUSDT", "SHORT", D("2"))
    assert position.leverage == 10

    signed = [r for r in seen if r.url.path != "/fapi/v1/time"]
    assert all(r.method == "GET" for r in seen)
    for request in signed:
        assert request.headers["X-MBX-APIKEY"] == API_KEY
        query = urlsplit(str(request.url)).query
        payload, signature = query.rsplit("&signature=", 1)
        expected = hmac.new(API_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
        assert signature == expected
        params = parse_qs(payload)
        # Server time, not the local clock, so drift does not break the signature.
        assert abs(int(params["timestamp"][0]) - 1_700_000_000_000) < 60_000


def test_only_read_only_endpoints_can_be_called() -> None:
    client = _client({}, [])
    with pytest.raises(PermissionError):
        client._get(FUTURES_URL, "/fapi/v1/order", {"symbol": "BTCUSDT"}, signed=True)
    with pytest.raises(PermissionError):
        client._get(SPOT_URL, "/sapi/v1/capital/withdraw/apply", signed=True)


def test_binance_errors_get_a_readable_message() -> None:
    client = _client(
        {
            "/fapi/v1/time": {"serverTime": 1},
            "/fapi/v3/account": httpx.Response(
                401, json={"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."}
            ),
        },
        [],
    )
    with pytest.raises(BinanceApiError) as info:
        client.account()
    assert info.value.code == -2015
    assert "whitelist" in info.value.friendly


# -- API: Binance --------------------------------------------------------------------------


class FakeBinance:
    """Stands in for BinanceAccountClient in API tests."""

    fail: BinanceApiError | None = None
    permissions_value = KeyPermissions(
        reading=True, futures=True, spot_trading=False, withdrawals=True, ip_restricted=False
    )
    created: list[tuple[str, str]] = []

    def __init__(self, api_key: str, api_secret: str) -> None:
        FakeBinance.created.append((api_key, api_secret))

    def __enter__(self) -> "FakeBinance":
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def account(self) -> FuturesAccount:
        if FakeBinance.fail is not None:
            raise FakeBinance.fail
        return FuturesAccount(D("100"), D("0"), D("100"), D("100"))

    def permissions(self) -> KeyPermissions:
        return FakeBinance.permissions_value

    def snapshot(self) -> FuturesAccount:
        return FuturesAccount(
            D("100"),
            D("-1.5"),
            D("98.5"),
            D("80"),
            [AssetBalance("USDT", D("100"), D("-1.5"), D("98.5"), D("80"))],
            [
                LivePosition(
                    "ETHUSDT",
                    "LONG",
                    D("0.1"),
                    D("3000"),
                    D("2985"),
                    D("-1.5"),
                    20,
                    D("2800"),
                    "cross",
                )
            ],
        )


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.values[key] = value
        return True

    def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0

    def hgetall(self, key: str) -> dict[str, str]:
        return {}


class FakeSession:
    def __init__(self, value: str) -> None:
        self.value = value

    def save(self) -> str:
        return self.value


class FakeTelegram:
    """Stands in for a Telethon client built from a string session."""

    needs_password = True
    logged_out: list[str] = []

    def __init__(self, session: str, api_id: int, api_hash: str) -> None:
        assert api_hash == API_HASH
        self.session = FakeSession(session or "fresh-auth-key")

    async def connect(self) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def send_code_request(self, phone: str) -> Any:
        if phone == "+19999999999":
            raise errors.PhoneNumberInvalidError(request=None)
        return SimpleNamespace(phone_code_hash="code-hash", type=SentCodeTypeApp(length=5))

    async def sign_in(
        self,
        phone: str | None = None,
        code: str | None = None,
        *,
        password: str | None = None,
        phone_code_hash: str | None = None,
    ) -> None:
        if password is not None:
            if password != "two-factor":
                raise errors.PasswordHashInvalidError(request=None)
            self.session.value += "+2fa"
            return
        assert phone_code_hash == "code-hash"
        if code != "12345":
            raise errors.PhoneCodeInvalidError(request=None)
        if FakeTelegram.needs_password:
            raise errors.SessionPasswordNeededError(request=None)
        self.session.value += "+signed"

    async def get_me(self) -> Any:
        return SimpleNamespace(id=802914594, first_name="Zk", last_name="Y", username="zk")

    async def log_out(self) -> None:
        FakeTelegram.logged_out.append(self.session.value)


@pytest.fixture
def box() -> SecretBox:
    return SecretBox(Fernet.generate_key())


@pytest.fixture
def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
def client(
    session_factory: sessionmaker[Session], tenant: Tenant, box: SecretBox, fake_redis: FakeRedis
) -> Iterator[TestClient]:
    def _get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    FakeBinance.fail = None
    FakeBinance.created = []
    FakeTelegram.needs_password = True
    FakeTelegram.logged_out = []
    settings = Settings(_env_file=None, telegram_tenant_id=tenant.id)
    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_redis] = lambda: fake_redis
    app.dependency_overrides[get_secret_box] = lambda: box
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_binance_client_factory] = lambda: FakeBinance
    app.dependency_overrides[get_telegram_client_factory] = lambda: FakeTelegram
    with TestClient(app) as test_client:
        test_client.headers["X-Tenant-ID"] = str(tenant.id)
        yield test_client
    app.dependency_overrides.clear()


def test_binance_key_is_checked_then_stored_encrypted(
    client: TestClient, session: Session, box: SecretBox
) -> None:
    assert client.get("/api/v1/connections/binance").json()["connected"] is False

    response = client.put(
        "/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["connected"] is True
    assert body["api_key_hint"] == "AAAA…kEy1"
    assert body["live_trading_enabled"] is False
    assert any("WITHDRAW" in w for w in body["warnings"])
    assert API_SECRET not in response.text

    row = session.scalar(select(ExchangeCredential))
    assert row is not None
    assert API_KEY not in row.api_key_encrypted
    assert box.decrypt(row.api_secret_encrypted) == API_SECRET

    [event] = session.scalars(select(TradeEvent).where(TradeEvent.entity_type == "connection"))
    assert event.to_state == "CONNECTED"
    assert API_SECRET not in json.dumps(event.payload)
    assert API_KEY not in json.dumps(event.payload)


def test_rejected_binance_key_is_not_stored(client: TestClient, session: Session) -> None:
    FakeBinance.fail = BinanceApiError("Invalid API-key", code=-2015, status=401)
    response = client.put(
        "/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET}
    )
    assert response.status_code == 400
    assert "whitelist" in response.json()["detail"]
    assert session.scalar(select(ExchangeCredential)) is None


def test_binance_key_with_spaces_inside_is_refused(client: TestClient) -> None:
    response = client.put(
        "/api/v1/connections/binance",
        json={"api_key": API_KEY[:20] + " " + API_KEY[20:], "api_secret": API_SECRET},
    )
    assert response.status_code == 422


def test_binance_account_and_disconnect(client: TestClient, session: Session) -> None:
    assert client.get("/api/v1/connections/binance/account").status_code == 400
    client.put("/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET})

    account = client.get("/api/v1/connections/binance/account").json()
    assert D(account["wallet_balance"]) == D("100")
    assert account["positions"][0]["symbol"] == "ETHUSDT"
    assert FakeBinance.created[-1] == (API_KEY, API_SECRET)

    assert client.delete("/api/v1/connections/binance").status_code == 204
    assert client.get("/api/v1/connections/binance").json()["connected"] is False
    assert session.scalar(select(ExchangeCredential)) is None


def test_binance_keys_are_tenant_scoped(client: TestClient, other_tenant: Tenant) -> None:
    client.put("/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET})
    other = client.get("/api/v1/connections/binance", headers={"X-Tenant-ID": str(other_tenant.id)})
    assert other.json()["connected"] is False


# -- API: Telegram -------------------------------------------------------------------------


def _credentials(client: TestClient) -> dict[str, Any]:
    response = client.put(
        "/api/v1/connections/telegram/credentials", json={"api_id": 12345, "api_hash": API_HASH}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_full_web_login_with_2fa(
    client: TestClient, session: Session, box: SecretBox, fake_redis: FakeRedis, tenant: Tenant
) -> None:
    status_ = _credentials(client)
    assert status_["configured"] is True and status_["logged_in"] is False
    assert API_HASH not in json.dumps(status_)

    started = client.post(
        "/api/v1/connections/telegram/login/start", json={"phone": "+62 851-5680-5404"}
    )
    assert started.status_code == 200, started.text
    assert started.json()["pending_step"] == "code"
    assert started.json()["pending_code_type"] == "app"
    assert started.json()["pending_phone_hint"] == "+628…404"
    # The half-finished login is encrypted in Redis, with an expiry.
    assert "code-hash" not in fake_redis.values[login_key(tenant.id)]

    code = client.post("/api/v1/connections/telegram/login/code", json={"code": "1 2 3 4 5"})
    assert code.json()["pending_step"] == "password"

    wrong = client.post("/api/v1/connections/telegram/login/password", json={"password": "nope"})
    assert wrong.status_code == 400
    assert wrong.json()["detail"] == "Password 2FA salah."

    done = client.post(
        "/api/v1/connections/telegram/login/password", json={"password": "two-factor"}
    )
    body = done.json()
    assert body["logged_in"] is True
    assert body["display_name"] == "Zk Y"
    assert body["pending_step"] is None
    assert login_key(tenant.id) not in fake_redis.values

    account = session.scalar(select(TelegramAccount))
    assert account is not None
    assert account.session_version == 1
    assert box.decrypt(account.session_encrypted or "") == "fresh-auth-key+2fa"
    events = [
        e.to_state for e in session.scalars(select(TradeEvent).order_by(TradeEvent.created_at))
    ]
    assert events == ["TELEGRAM_CREDENTIALS_SAVED", "LOGGED_IN"]
    for event in session.scalars(select(TradeEvent)):
        assert "two-factor" not in json.dumps(event.payload)


def test_login_without_2fa_and_logout(client: TestClient, session: Session) -> None:
    FakeTelegram.needs_password = False
    _credentials(client)
    client.post("/api/v1/connections/telegram/login/start", json={"phone": "+6285156805404"})
    body = client.post("/api/v1/connections/telegram/login/code", json={"code": "12345"}).json()
    assert body["logged_in"] is True

    out = client.post("/api/v1/connections/telegram/logout").json()
    assert out["logged_in"] is False
    assert FakeTelegram.logged_out == ["fresh-auth-key+signed"]
    account = session.scalar(select(TelegramAccount))
    assert account is not None and account.session_encrypted is None
    assert account.session_version == 2


@pytest.mark.parametrize(
    ("phone", "message"),
    [("085156805404", "+62"), ("+19999999999", "tidak valid"), ("abc", "tidak valid")],
)
def test_bad_phone_numbers_explain_the_format(client: TestClient, phone: str, message: str) -> None:
    _credentials(client)
    response = client.post("/api/v1/connections/telegram/login/start", json={"phone": phone})
    assert response.status_code in (400, 422)
    assert message in json.dumps(response.json())


def test_wrong_code_and_expired_login(
    client: TestClient, fake_redis: FakeRedis, tenant: Tenant
) -> None:
    _credentials(client)
    early = client.post("/api/v1/connections/telegram/login/code", json={"code": "12345"})
    assert "kedaluwarsa" in early.json()["detail"]

    client.post("/api/v1/connections/telegram/login/start", json={"phone": "+6285156805404"})
    wrong = client.post("/api/v1/connections/telegram/login/code", json={"code": "54321"})
    assert wrong.status_code == 400
    assert "Kode login salah" in wrong.json()["detail"]

    client.post("/api/v1/connections/telegram/login/cancel")
    assert login_key(tenant.id) not in fake_redis.values


def test_new_api_credentials_end_the_old_login(client: TestClient, session: Session) -> None:
    FakeTelegram.needs_password = False
    _credentials(client)
    client.post("/api/v1/connections/telegram/login/start", json={"phone": "+6285156805404"})
    client.post("/api/v1/connections/telegram/login/code", json={"code": "12345"})

    same = _credentials(client)
    assert same["logged_in"] is True  # saving the same values changes nothing

    response = client.put(
        "/api/v1/connections/telegram/credentials", json={"api_id": 999, "api_hash": API_HASH}
    )
    assert response.json()["logged_in"] is False


def test_api_hash_must_look_like_one(client: TestClient) -> None:
    response = client.put(
        "/api/v1/connections/telegram/credentials", json={"api_id": 1, "api_hash": "short"}
    )
    assert response.status_code == 422


def test_telegram_login_only_for_the_listener_tenant(
    client: TestClient, other_tenant: Tenant
) -> None:
    headers = {"X-Tenant-ID": str(other_tenant.id)}
    status_ = client.get("/api/v1/connections/telegram", headers=headers).json()
    assert status_["available"] is False
    response = client.put(
        "/api/v1/connections/telegram/credentials",
        json={"api_id": 1, "api_hash": API_HASH},
        headers=headers,
    )
    assert response.status_code == 409


def test_listener_state_is_reported(client: TestClient, fake_redis: FakeRedis) -> None:
    from datetime import UTC, datetime

    fake_redis.values[LISTENER_HEARTBEAT_KEY] = datetime.now(UTC).isoformat()
    fake_redis.values[LISTENER_STATE_KEY] = json.dumps(
        {"state": "waiting_login", "detail": "Belum login Telegram.", "source": None}
    )
    listener = client.get("/api/v1/connections/telegram").json()["listener"]
    assert listener["online"] is True
    assert listener["state"] == "waiting_login"


# -- listener login resolution -------------------------------------------------------------


def test_listener_prefers_the_web_login_then_the_session_file(
    session_factory: sessionmaker[Session],
    session: Session,
    tenant: Tenant,
    box: SecretBox,
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    settings = Settings(
        _env_file=None,
        telegram_api_id=111,
        telegram_api_hash="envhash",
        telegram_session_name=str(tmp_path / "telegram"),
    )
    assert resolve_login(settings, session_factory, box, tenant.id) is None

    (tmp_path / "telegram.session").write_bytes(b"")
    login = resolve_login(settings, session_factory, box, tenant.id)
    assert login is not None and login.source == "file" and login.api_id == 111

    session.add(
        TelegramAccount(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            api_id=222,
            api_hash_encrypted=box.encrypt(API_HASH),
            session_encrypted=box.encrypt("web-session"),
            session_version=3,
        )
    )
    session.commit()
    login = resolve_login(settings, session_factory, box, tenant.id)
    assert login is not None
    assert (login.source, login.api_id, login.session, login.fingerprint) == (
        "web",
        222,
        "web-session",
        ("web", 3),
    )


def test_normalize_phone() -> None:
    assert normalize_phone("+62 851-5680-5404") == "+6285156805404"
    assert normalize_phone("006285156805404") == "+6285156805404"
    assert normalize_phone("6285156805404") == "+6285156805404"


def test_binance_account_is_cached_briefly(client: TestClient, fake_redis: FakeRedis) -> None:
    client.put("/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET})
    before = len(FakeBinance.created)
    first = client.get("/api/v1/connections/binance/account").json()
    second = client.get("/api/v1/connections/binance/account").json()
    assert first == second
    assert len(FakeBinance.created) == before + 1  # one Binance call for both reads
    # A new key (or removing it) clears the cache.
    client.put("/api/v1/connections/binance", json={"api_key": API_KEY, "api_secret": API_SECRET})
    created = len(FakeBinance.created)
    client.get("/api/v1/connections/binance/account")
    assert len(FakeBinance.created) == created + 1
