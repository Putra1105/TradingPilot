from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Order, Signal, TradeEvent
from app.domain.state_machine import ORDER_TRANSITIONS, SIGNAL_TRANSITIONS, ensure_transition


def transition(
    session: Session, entity: Signal | Order, to_state: str, payload: dict[str, Any] | None = None
) -> None:
    """Move a signal or order to a new state and append the audit event. The only way to
    change a status."""
    if isinstance(entity, Signal):
        table, entity_type = SIGNAL_TRANSITIONS, "signal"
    else:
        table, entity_type = ORDER_TRANSITIONS, "order"

    from_state = entity.status
    ensure_transition(table, from_state, to_state)
    entity.status = to_state
    session.add(
        TradeEvent(
            tenant_id=entity.tenant_id,
            entity_type=entity_type,
            entity_id=entity.id,
            from_state=from_state,
            to_state=to_state,
            payload=payload,
        )
    )
