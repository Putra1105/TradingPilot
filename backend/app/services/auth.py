"""Dashboard login: one password per tenant, sessions in Redis.

- The password is set from the server CLI (sudo tradepilot set-password), never from the
  web, so nobody who only reaches the dashboard can claim it.
- Stored as a scrypt hash (stdlib), compared in constant time.
- A login creates a random session token (HttpOnly cookie). Redis keeps token -> tenant
  with a TTL; logging out deletes it. Changing the password ends every session.
- Failed logins are counted per tenant: after MAX_FAILED_LOGINS in the window, further
  attempts are refused until the window passes.
- Until a tenant has a password, the dashboard keeps working with the tenant id alone (as
  before), but REAL mode cannot be chosen (services/trading_mode.py).
"""

import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime

from redis import Redis
from sqlalchemy.orm import Session

from app.db.models import DashboardLogin, TradeEvent

SESSION_COOKIE = "tp_session"
MIN_PASSWORD_LENGTH = 10
MAX_FAILED_LOGINS = 5
FAILED_WINDOW_SECONDS = 15 * 60

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


class LoginRefused(Exception):
    """Wrong password, unknown tenant, or too many attempts. The message is user-facing."""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return hmac.compare_digest(digest, expected)


def password_problem(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password minimal {MIN_PASSWORD_LENGTH} karakter."
    if password.strip() != password:
        return "Password tidak boleh diawali atau diakhiri spasi."
    return None


def has_password(session: Session, tenant_id: uuid.UUID) -> bool:
    return session.get(DashboardLogin, tenant_id) is not None


def _session_key(token: str) -> str:
    # Only a hash of the token is stored, so a Redis dump does not hand out sessions.
    return "tradepilot:session:" + hashlib.sha256(token.encode()).hexdigest()


def _sessions_of(tenant_id: uuid.UUID) -> str:
    return f"tradepilot:sessions:{tenant_id}"


def _failed_key(tenant_id: uuid.UUID) -> str:
    return f"tradepilot:login_failed:{tenant_id}"


def end_all_sessions(redis: Redis, tenant_id: uuid.UUID) -> None:
    keys = list(redis.smembers(_sessions_of(tenant_id)))  # type: ignore[arg-type]
    if keys:
        redis.delete(*keys)
    redis.delete(_sessions_of(tenant_id))


def set_password(
    session: Session, redis: Redis | None, tenant_id: uuid.UUID, password: str
) -> None:
    if problem := password_problem(password):
        raise ValueError(problem)
    row = session.get(DashboardLogin, tenant_id)
    now = datetime.now(UTC)
    if row is None:
        row = DashboardLogin(tenant_id=tenant_id, password_hash="", password_set_at=now)
        session.add(row)
    row.password_hash = hash_password(password)
    row.password_set_at = now
    session.add(
        TradeEvent(
            tenant_id=tenant_id,
            entity_type="auth",
            entity_id=tenant_id,
            from_state=None,
            to_state="PASSWORD_SET",
            payload=None,
        )
    )
    if redis is not None:
        end_all_sessions(redis, tenant_id)


def check_password(session: Session, redis: Redis, tenant_id: uuid.UUID, password: str) -> None:
    """Raise LoginRefused unless the password is right. Counts failures."""
    failed_key = _failed_key(tenant_id)
    failures = int(redis.get(failed_key) or 0)  # type: ignore[arg-type]
    if failures >= MAX_FAILED_LOGINS:
        raise LoginRefused("Terlalu banyak percobaan gagal. Coba lagi dalam 15 menit.")
    row = session.get(DashboardLogin, tenant_id)
    if row is None or not verify_password(password, row.password_hash):
        pipe = redis.pipeline()
        pipe.incr(failed_key)
        pipe.expire(failed_key, FAILED_WINDOW_SECONDS)
        pipe.execute()
        raise LoginRefused("Tenant ID atau password salah.")
    redis.delete(failed_key)


def login(
    session: Session, redis: Redis, tenant_id: uuid.UUID, password: str, ttl_seconds: int
) -> str:
    check_password(session, redis, tenant_id, password)
    token = secrets.token_urlsafe(32)
    key = _session_key(token)
    redis.set(key, str(tenant_id), ex=ttl_seconds)
    redis.sadd(_sessions_of(tenant_id), key)
    redis.expire(_sessions_of(tenant_id), ttl_seconds)
    return token


def session_tenant(redis: Redis, token: str | None) -> uuid.UUID | None:
    if not token:
        return None
    value = redis.get(_session_key(token))
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def logout(redis: Redis, token: str | None) -> None:
    if not token:
        return
    key = _session_key(token)
    tenant = redis.get(key)
    redis.delete(key)
    if tenant:
        redis.srem(f"tradepilot:sessions:{tenant}", key)
