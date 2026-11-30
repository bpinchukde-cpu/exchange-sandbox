import time

import httpx
import pytest

from exchange_sandbox import signing
from helpers import OTHER_KEY, OTHER_SECRET, order_body, signed_request

ORDERS = "/api/v1/orders"


async def test_public_endpoints(http: httpx.AsyncClient) -> None:
    server_time = (await http.get("/api/v1/time")).json()["server_time"]
    assert abs(server_time - time.time() * 1000) < 5_000
    instruments = (await http.get("/api/v1/instruments")).json()
    assert {i["symbol"] for i in instruments} == {"DEMO-USD", "TEST-USD"}
    assert instruments[0]["reference_price"] == "100.00"


# -- authentication -------------------------------------------------------------


async def test_missing_auth(http: httpx.AsyncClient) -> None:
    resp = await http.get(f"{ORDERS}/open")
    assert resp.status_code == 401
    assert resp.json()["code"] == "MISSING_AUTH"


@pytest.mark.parametrize(
    ("kwargs", "status", "code"),
    [
        ({"key": "nobody"}, 401, "UNKNOWN_API_KEY"),
        ({"secret": "wrong"}, 401, "INVALID_SIGNATURE"),
        ({"timestamp": int(time.time() * 1000) - 60_000}, 401, "TIMESTAMP_OUT_OF_WINDOW"),
        ({"timestamp": int(time.time() * 1000) + 30_000}, 401, "TIMESTAMP_OUT_OF_WINDOW"),
        ({"headers": {signing.HEADER_TIMESTAMP: "soon"}}, 400, "VALIDATION_ERROR"),
    ],
)
async def test_auth_failures(
    http: httpx.AsyncClient, kwargs: dict[str, object], status: int, code: str
) -> None:
    resp = await signed_request(http, "GET", f"{ORDERS}/open", **kwargs)  # type: ignore[arg-type]
    assert (resp.status_code, resp.json()["code"]) == (status, code)


async def test_recv_window_header_extends_window(http: httpx.AsyncClient) -> None:
    stale = int(time.time() * 1000) - 10_000
    window = {signing.HEADER_RECV_WINDOW: "20000"}
    resp = await signed_request(http, "GET", f"{ORDERS}/open", timestamp=stale, headers=window)
    assert resp.status_code == 200


async def test_tampered_body_is_rejected(http: httpx.AsyncClient) -> None:
    body = order_body()
    ts = int(time.time() * 1000)
    sig = signing.sign("demo-secret", ts, "POST", ORDERS, (), b'{"quantity": "1"}')
    resp = await http.post(
        ORDERS,
        json=body,
        headers={"X-API-KEY": "demo-key", "X-TIMESTAMP": str(ts), "X-SIGNATURE": sig},
    )
    assert resp.json()["code"] == "INVALID_SIGNATURE"


# -- orders ---------------------------------------------------------------------


async def test_place_query_and_cancel(http: httpx.AsyncClient) -> None:
    created = await signed_request(http, "POST", ORDERS, body=order_body())
    assert created.status_code == 201
    order = created.json()
    assert order["status"] == "NEW"
    assert created.headers["X-Used-Weight"] == "1"

    by_id = await signed_request(http, "GET", f"{ORDERS}/{order['order_id']}")
    by_cid = await signed_request(http, "GET", f"{ORDERS}/by-client-id/cid-1")
    assert by_id.json() == by_cid.json() == order

    open_orders = await signed_request(
        http, "GET", f"{ORDERS}/open", params={"instrument": "DEMO-USD"}
    )
    assert [o["order_id"] for o in open_orders.json()] == [order["order_id"]]
    none_open = await signed_request(
        http, "GET", f"{ORDERS}/open", params={"instrument": "TEST-USD"}
    )
    assert none_open.json() == []

    canceled = await signed_request(http, "DELETE", f"{ORDERS}/{order['order_id']}")
    assert canceled.json()["status"] == "CANCELED"
    again = await signed_request(http, "DELETE", f"{ORDERS}/{order['order_id']}")
    assert (again.status_code, again.json()["code"]) == (409, "ORDER_NOT_CANCELABLE")


async def test_idempotent_replay_and_conflict(http: httpx.AsyncClient) -> None:
    first = await signed_request(http, "POST", ORDERS, body=order_body())
    replay = await signed_request(http, "POST", ORDERS, body=order_body())
    assert replay.status_code == 200
    assert replay.headers["X-Idempotent-Replay"] == "true"
    assert replay.json() == first.json()

    conflict = await signed_request(http, "POST", ORDERS, body=order_body(quantity="2"))
    assert (conflict.status_code, conflict.json()["code"]) == (409, "CLIENT_ORDER_ID_CONFLICT")
    assert len((await http.get("/admin/orders")).json()) == 1


async def test_orders_are_private_to_their_key(http: httpx.AsyncClient) -> None:
    order = (await signed_request(http, "POST", ORDERS, body=order_body())).json()
    other = {"key": OTHER_KEY, "secret": OTHER_SECRET}
    resp = await signed_request(http, "GET", f"{ORDERS}/{order['order_id']}", **other)  # type: ignore[arg-type]
    assert (resp.status_code, resp.json()["code"]) == (404, "ORDER_NOT_FOUND")
    resp = await signed_request(http, "GET", f"{ORDERS}/by-client-id/cid-1", **other)  # type: ignore[arg-type]
    assert resp.status_code == 404


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"side": "SIDEWAYS"}, "VALIDATION_ERROR"),
        ({"quantity": "-1"}, "VALIDATION_ERROR"),
        ({"extra": "field"}, "VALIDATION_ERROR"),
        ({"client_order_id": "has spaces"}, "VALIDATION_ERROR"),
        ({"instrument": "NOPE-USD"}, "UNKNOWN_INSTRUMENT"),
        ({"price": "95.001"}, "INVALID_PRICE"),
    ],
)
async def test_order_validation(
    http: httpx.AsyncClient, overrides: dict[str, str], code: str
) -> None:
    resp = await signed_request(http, "POST", ORDERS, body=order_body(**overrides))
    assert (resp.status_code, resp.json()["code"]) == (400, code)
    assert resp.json()["message"]


# -- admin ----------------------------------------------------------------------


async def test_admin_price_fills_resting_orders_and_reset_clears(http: httpx.AsyncClient) -> None:
    order = (await signed_request(http, "POST", ORDERS, body=order_body())).json()
    resp = await http.post(
        "/admin/price", json={"instrument": "DEMO-USD", "price": "94", "liquidity": "0.5"}
    )
    assert resp.json() == {"instrument": "DEMO-USD", "reference_price": "94"}
    state = (await signed_request(http, "GET", f"{ORDERS}/{order['order_id']}")).json()
    assert (state["status"], state["filled_qty"]) == ("PARTIALLY_FILLED", "0.5")

    admin_view = (await http.get("/admin/orders")).json()
    assert admin_view[0]["owner"] == "demo-key"

    assert (await http.post("/admin/reset")).json() == {"status": "ok"}
    assert (await http.get("/admin/orders")).json() == []
    instruments = (await http.get("/api/v1/instruments")).json()
    assert instruments[0]["reference_price"] == "100.00"
