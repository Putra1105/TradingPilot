"""Dashboard login. The password itself is set on the server: sudo tradepilot set-password."""

import contextlib
import uuid
from typing import Annotated

from fastapi import APIRouter, Cookie, Header, HTTPException, Response, status
from pydantic import BaseModel, Field, SecretStr
from redis.exceptions import RedisError

from app.api.deps import DbSession, RedisClient
from app.core.config import get_settings
from app.db.models import Tenant
from app.services.auth import (
    SESSION_COOKIE,
    LoginRefused,
    has_password,
    login,
    logout,
    session_tenant,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
NO_SESSION_STORE = "session store unavailable"


class LoginIn(BaseModel):
    tenant_id: uuid.UUID
    password: SecretStr = Field(min_length=1, max_length=256)


class AuthStatusOut(BaseModel):
    password_set: bool
    logged_in: bool


@router.get("/status", response_model=AuthStatusOut)
def auth_status(
    db: DbSession,
    redis: RedisClient,
    x_tenant_id: Annotated[uuid.UUID, Header(alias="X-Tenant-ID")],
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> AuthStatusOut:
    if db.get(Tenant, x_tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tenant not found")
    if not has_password(db, x_tenant_id):
        return AuthStatusOut(password_set=False, logged_in=False)
    try:
        logged_in = session_tenant(redis, session_token) == x_tenant_id
    except RedisError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NO_SESSION_STORE) from exc
    return AuthStatusOut(password_set=True, logged_in=logged_in)


@router.post("/login", response_model=AuthStatusOut)
def do_login(body: LoginIn, response: Response, db: DbSession, redis: RedisClient) -> AuthStatusOut:
    settings = get_settings()
    if db.get(Tenant, body.tenant_id) is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tenant ID atau password salah.")
    if not has_password(db, body.tenant_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Password dashboard belum dibuat. Di server jalankan: sudo tradepilot set-password",
        )
    ttl = settings.dashboard_session_hours * 3600
    try:
        token = login(db, redis, body.tenant_id, body.password.get_secret_value(), ttl)
    except LoginRefused as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    except RedisError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NO_SESSION_STORE) from exc
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=ttl,
        httponly=True,
        samesite="strict",
        secure=settings.dashboard_cookie_secure,
        path="/",
    )
    return AuthStatusOut(password_set=True, logged_in=True)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def do_logout(
    response: Response,
    redis: RedisClient,
    session_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> Response:
    with contextlib.suppress(RedisError):
        logout(redis, session_token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response
