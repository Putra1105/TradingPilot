import uuid
from functools import lru_cache
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, status
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Tenant
from app.db.session import get_db
from app.services.auth import SESSION_COOKIE, has_password, session_tenant

DbSession = Annotated[Session, Depends(get_db)]

LOGIN_REQUIRED = "login required"


@lru_cache
def get_redis() -> Redis:
    return Redis.from_url(
        get_settings().redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2
    )


RedisClient = Annotated[Redis, Depends(get_redis)]


def get_tenant_id(
    db: DbSession,
    redis: RedisClient,
    x_tenant_id: Annotated[uuid.UUID, Header(alias="X-Tenant-ID")],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> uuid.UUID:
    """The tenant of the request.

    A tenant with a dashboard password (services/auth.py) must also send a session cookie
    for that same tenant. A tenant without one is still identified by the header alone,
    which is only safe on a private, single-user deployment; REAL mode requires a password.
    """
    if db.get(Tenant, x_tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tenant not found")
    if has_password(db, x_tenant_id):
        try:
            logged_in = session_tenant(redis, session_token)
        except RedisError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "session store unavailable"
            ) from exc
        if logged_in != x_tenant_id:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, LOGIN_REQUIRED)
    return x_tenant_id


TenantId = Annotated[uuid.UUID, Depends(get_tenant_id)]
