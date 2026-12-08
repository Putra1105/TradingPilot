import pytest

from app.domain.enums import OrderStatus, SignalStatus
from app.domain.state_machine import (
    ORDER_TRANSITIONS,
    SIGNAL_TRANSITIONS,
    InvalidTransition,
    ensure_transition,
)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (None, SignalStatus.RECEIVED),
        (SignalStatus.RECEIVED, SignalStatus.ACCEPTED),
        (SignalStatus.RECEIVED, SignalStatus.REJECTED),
        (SignalStatus.ACCEPTED, SignalStatus.EXECUTED),
    ],
)
def test_allowed_signal_transitions(current: str | None, target: str) -> None:
    ensure_transition(SIGNAL_TRANSITIONS, current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (None, SignalStatus.ACCEPTED),
        (SignalStatus.REJECTED, SignalStatus.ACCEPTED),
        (SignalStatus.EXECUTED, SignalStatus.ACCEPTED),
        (SignalStatus.RECEIVED, SignalStatus.EXECUTED),
    ],
)
def test_forbidden_signal_transitions(current: str | None, target: str) -> None:
    with pytest.raises(InvalidTransition):
        ensure_transition(SIGNAL_TRANSITIONS, current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (OrderStatus.FILLED, OrderStatus.PENDING),
        (OrderStatus.PENDING, OrderStatus.FILLED),
        (OrderStatus.CANCELLED, OrderStatus.SUBMITTED),
        (None, OrderStatus.SUBMITTED),
    ],
)
def test_forbidden_order_transitions(current: str | None, target: str) -> None:
    with pytest.raises(InvalidTransition):
        ensure_transition(ORDER_TRANSITIONS, current, target)


def test_every_status_has_an_entry() -> None:
    assert set(SignalStatus) <= set(SIGNAL_TRANSITIONS)
    assert set(OrderStatus) <= set(ORDER_TRANSITIONS)
