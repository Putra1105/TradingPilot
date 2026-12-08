import uuid
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.db.models import Tenant
from app.db.session import get_db

DbSession = Annotated[Session, Depends(get_db)]


def get_tenant_id(
    db: DbSession, x_tenant_id: Annotated[uuid.UUID, Header(alias="X-Tenant-ID")]
) -> uuid.UUID:
    """Placeholder tenant resolution until real authentication exists.

    Fine for a single personal deployment; must be replaced by an authenticated identity
    before any multi-user (SaaS) exposure.
    """
    if db.get(Tenant, x_tenant_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tenant not found")
    return x_tenant_id


TenantId = Annotated[uuid.UUID, Depends(get_tenant_id)]
