from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Order, Position, Signal, TradeEvent
from app.domain.state_machine import (
    ORDER_TRANSITIONS,
    POSITION_TRANSITIONS,
    SIGNAL_TRANSITIONS,
    ensure_transition,
)

_TABLES = {
    Signal: (SIGNAL_TRANSITIONS, "signal"),
    Order: (ORDER_TRANSITIONS, "order"),
    Position: (POSITION_TRANSITIONS, "position"),
}


def transition(
    session: Session,
    entity: Signal | Order | Position,
    to_state: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Move a signal, order or position to a new state and append the audit event. The only
    way to change a status."""
    table, entity_type = _TABLES[type(entity)]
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
