from collections.abc import Mapping

from app.domain.enums import OrderStatus, PositionStatus, SignalStatus


class InvalidTransition(Exception):
    pass


SIGNAL_TRANSITIONS: Mapping[str | None, frozenset[str]] = {
    None: frozenset({SignalStatus.RECEIVED}),
    SignalStatus.RECEIVED: frozenset({SignalStatus.ACCEPTED, SignalStatus.REJECTED}),
    SignalStatus.ACCEPTED: frozenset({SignalStatus.EXECUTED, SignalStatus.FAILED}),
    SignalStatus.REJECTED: frozenset(),
    SignalStatus.EXECUTED: frozenset(),
    SignalStatus.FAILED: frozenset(),
}

ORDER_TRANSITIONS: Mapping[str | None, frozenset[str]] = {
    None: frozenset({OrderStatus.PENDING}),
    OrderStatus.PENDING: frozenset(
        {OrderStatus.SUBMITTED, OrderStatus.REJECTED, OrderStatus.FAILED}
    ),
    OrderStatus.SUBMITTED: frozenset(
        {
            OrderStatus.PARTIALLY_FILLED,
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.FAILED,
        }
    ),
    OrderStatus.PARTIALLY_FILLED: frozenset(
        {OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELLED}
    ),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.FAILED: frozenset(),
}


# OPEN -> OPEN records a partial take-profit; the position stays open for the rest.
POSITION_TRANSITIONS: Mapping[str | None, frozenset[str]] = {
    None: frozenset({PositionStatus.OPEN}),
    PositionStatus.OPEN: frozenset({PositionStatus.OPEN, PositionStatus.CLOSED}),
    PositionStatus.CLOSED: frozenset(),
}


def ensure_transition(
    table: Mapping[str | None, frozenset[str]], current: str | None, target: str
) -> None:
    allowed = table.get(current)
    if allowed is None or target not in allowed:
        raise InvalidTransition(f"{current} -> {target} is not allowed")
