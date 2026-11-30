"""Use cases of :class:`OrderService`, wired to in-memory adapters."""

import asyncio
from decimal import Decimal

import pytest

from exchange_sandbox.application.commands import PlaceOrder
from exchange_sandbox.application.services import OrderService
from exchange_sandbox.domain.errors import (
    ClientOrderIdConflict,
    DomainError,
    InvalidPrice,
    InvalidQuantity,
    InvalidTimeInForce,
    OrderNotCancelable,
    OrderNotFound,
    UnknownInstrument,
)
from exchange_sandbox.domain.events import OrderUpdated
from exchange_sandbox.domain.model import OrderStatus, OrderType, Side, TimeInForce
from exchange_sandbox.infrastructure.event_bus import QueueEventBus
from exchange_sandbox.infrastructure.memory import InMemoryMarketRepository, InMemoryOrderRepository

D = Decimal


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[OrderUpdated] = []

    def publish(self, event: OrderUpdated) -> None:
        self.events.append(event)

    def statuses(self) -> list[tuple[str, OrderStatus]]:
        return [(e.order.order_id, e.order.status) for e in self.events]


def make_service(publisher: object) -> OrderService:
    return OrderService(
        InMemoryOrderRepository(),
        InMemoryMarketRepository(),
        publisher,  # type: ignore[arg-type]
        clock=lambda: 1_000,
    )


@pytest.fixture
def published() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def service(published: RecordingPublisher) -> OrderService:
    return make_service(published)


def limit(side: Side, qty: str, price: str, **kw: object) -> PlaceOrder:
    return PlaceOrder("DEMO-USD", side, OrderType.LIMIT, D(qty), D(price), **kw)  # type: ignore[arg-type]


def market(side: Side, qty: str, **kw: object) -> PlaceOrder:
    return PlaceOrder("DEMO-USD", side, OrderType.MARKET, D(qty), **kw)  # type: ignore[arg-type]


# -- idempotency ----------------------------------------------------------------


def test_repeated_client_order_id_returns_existing_order(service: OrderService) -> None:
    first, created = service.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    again, created_again = service.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    assert created and not created_again
    assert again is first
    assert len(service.all_orders()) == 1


def test_client_order_id_reuse_with_different_params_is_a_conflict(service: OrderService) -> None:
    service.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    with pytest.raises(ClientOrderIdConflict, match="c-1 was used for a different order"):
        service.place("k", limit(Side.BUY, "2", "90", client_order_id="c-1"))
    assert len(service.all_orders()) == 1


def test_client_order_ids_are_scoped_per_key(service: OrderService) -> None:
    service.place("k1", limit(Side.BUY, "1", "90", client_order_id="same"))
    service.place("k2", limit(Side.BUY, "1", "90", client_order_id="same"))
    assert len(service.all_orders()) == 2
    with pytest.raises(OrderNotFound):
        service.get("k2", service.get_by_client_id("k1", "same").order_id)
    with pytest.raises(OrderNotFound, match="client order id nope not found"):
        service.get_by_client_id("k1", "nope")


def test_missing_client_order_id_is_generated(service: OrderService) -> None:
    order, _ = service.place("k", limit(Side.BUY, "1", "90"))
    assert order.client_order_id.startswith("auto-")


# -- validation -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("req", "error"),
    [
        (PlaceOrder("NOPE", Side.BUY, OrderType.MARKET, D(1)), UnknownInstrument),
        (market(Side.BUY, "0.0005"), InvalidQuantity),
        (market(Side.BUY, "1.0001"), InvalidQuantity),
        (PlaceOrder("DEMO-USD", Side.BUY, OrderType.LIMIT, D(1)), InvalidPrice),
        (limit(Side.BUY, "1", "90.001"), InvalidPrice),
        (market(Side.BUY, "1", price=D("90")), InvalidPrice),
        (market(Side.BUY, "1", time_in_force=TimeInForce.POST_ONLY), InvalidTimeInForce),
    ],
)
def test_invalid_orders_are_refused(
    service: OrderService,
    published: RecordingPublisher,
    req: PlaceOrder,
    error: type[DomainError],
) -> None:
    with pytest.raises(error):
        service.place("k", req)
    assert service.all_orders() == []
    assert published.events == []


def test_refused_orders_do_not_use_up_order_ids(service: OrderService) -> None:
    with pytest.raises(InvalidPrice):
        service.place("k", limit(Side.BUY, "1", "90.001"))
    order, _ = service.place("k", limit(Side.BUY, "1", "90"))
    assert (order.order_id, order.client_order_id) == ("ord-00000001", "auto-00000001")


# -- matching -------------------------------------------------------------------


def test_market_order_fills_at_reference_price(service: OrderService) -> None:
    order, _ = service.place("k", market(Side.SELL, "2"))
    assert order.status is OrderStatus.FILLED
    assert order.avg_fill_price == D("100.00")


def test_limit_order_rests_until_price_crosses(service: OrderService) -> None:
    buy, _ = service.place("k", limit(Side.BUY, "1", "95"))
    sell, _ = service.place("k", limit(Side.SELL, "1", "105"))
    assert buy.status is sell.status is OrderStatus.NEW
    service.set_reference_price("DEMO-USD", D("96"))
    assert buy.status is OrderStatus.NEW
    service.set_reference_price("DEMO-USD", D("95"))
    assert buy.status is OrderStatus.FILLED
    assert buy.avg_fill_price == D("95")  # limit orders fill at their own price
    service.set_reference_price("DEMO-USD", D("110"))
    assert sell.status is OrderStatus.FILLED
    assert service.open_orders("k") == []


def test_marketable_limit_fills_on_placement(service: OrderService) -> None:
    order, _ = service.place("k", limit(Side.BUY, "1", "101"))
    assert order.status is OrderStatus.FILLED


def test_liquidity_cap_produces_partial_fills(service: OrderService) -> None:
    order, _ = service.place("k", limit(Side.BUY, "1", "95"))
    service.set_reference_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    assert (order.status, order.filled_qty) == (OrderStatus.PARTIALLY_FILLED, D("0.4"))
    service.set_reference_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    service.set_reference_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    assert (order.status, order.filled_qty) == (OrderStatus.FILLED, D("1"))


def test_market_remainder_expires_when_liquidity_is_short(service: OrderService) -> None:
    service.set_reference_price("DEMO-USD", D("100"), liquidity=D("0.25"))
    order, _ = service.place("k", market(Side.BUY, "1"))
    assert (order.status, order.filled_qty) == (OrderStatus.EXPIRED, D("0.25"))


def test_ioc_expires_unfilled_and_post_only_rejects_when_crossing(service: OrderService) -> None:
    ioc, _ = service.place("k", limit(Side.BUY, "1", "90", time_in_force=TimeInForce.IOC))
    assert ioc.status is OrderStatus.EXPIRED
    rejected, _ = service.place(
        "k", limit(Side.BUY, "1", "110", time_in_force=TimeInForce.POST_ONLY)
    )
    assert rejected.status is OrderStatus.REJECTED
    resting, _ = service.place("k", limit(Side.BUY, "1", "90", time_in_force=TimeInForce.POST_ONLY))
    assert resting.status is OrderStatus.NEW


def test_cancel_open_order_then_cancel_again_fails(service: OrderService) -> None:
    order, _ = service.place("k", limit(Side.BUY, "1", "90"))
    assert service.cancel("k", order.order_id).status is OrderStatus.CANCELED
    with pytest.raises(OrderNotCancelable, match="is CANCELED"):
        service.cancel("k", order.order_id)


def test_set_price_validation(service: OrderService) -> None:
    with pytest.raises(UnknownInstrument):
        service.set_reference_price("NOPE", D("1"))
    with pytest.raises(InvalidPrice):
        service.set_reference_price("DEMO-USD", D("0"))


def test_reset_drops_orders_and_restores_prices(service: OrderService) -> None:
    service.place("k", limit(Side.BUY, "1", "90"))
    service.set_reference_price("DEMO-USD", D("50"))
    service.reset()
    assert service.all_orders() == []
    assert [str(m.price) for m in service.markets()] == ["100.00", "2500.0"]
    order, _ = service.place("k", limit(Side.BUY, "1", "90"))
    assert order.order_id == "ord-00000001"


# -- events ---------------------------------------------------------------------


def test_every_transition_is_published_in_order(
    service: OrderService, published: RecordingPublisher
) -> None:
    resting, _ = service.place("k", limit(Side.BUY, "1", "95"))
    service.place("k", market(Side.BUY, "1", client_order_id="m"))
    service.set_reference_price("DEMO-USD", D("94"), liquidity=D("0.4"))
    service.cancel("k", resting.order_id)
    assert published.statuses() == [
        ("ord-00000001", OrderStatus.NEW),
        ("ord-00000002", OrderStatus.NEW),
        ("ord-00000002", OrderStatus.FILLED),
        ("ord-00000001", OrderStatus.PARTIALLY_FILLED),
        ("ord-00000001", OrderStatus.CANCELED),
    ]
    # Each event holds a snapshot, not the live order.
    assert [e.order.version for e in published.events if e.order.order_id == "ord-00000001"] == [
        1,
        2,
        3,
    ]


def test_idempotent_replay_publishes_nothing(
    service: OrderService, published: RecordingPublisher
) -> None:
    service.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    service.place("k", limit(Side.BUY, "1", "90", client_order_id="c-1"))
    assert len(published.events) == 1


async def test_subscribers_receive_every_transition() -> None:
    bus = QueueEventBus()
    service = make_service(bus)
    queue: asyncio.Queue[OrderUpdated] = bus.subscribe("k")
    other = bus.subscribe("someone-else")
    order, _ = service.place("k", limit(Side.BUY, "1", "101"))
    events = [queue.get_nowait().order for _ in range(queue.qsize())]
    assert [e.status for e in events] == ["NEW", "FILLED"]
    assert other.empty()
    bus.unsubscribe("k", queue)
    service.cancel("k", service.place("k", limit(Side.BUY, "1", "90"))[0].order_id)
    assert queue.empty()
    assert order.version == 2
