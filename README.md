# exchange-sandbox

[![CI](https://github.com/bpinchukde-cpu/exchange-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/bpinchukde-cpu/exchange-sandbox/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)

A local mock trading venue (REST + WebSocket) for integration-testing trading
clients against failures, plus an async client that shows one way to survive them.

## Why

The failures that hurt trading clients are the ones you cannot trigger on demand
against a real venue: the order that was accepted but whose response never
arrived, a 503 in the middle of a burst, a throttling response with a
`Retry-After`, a stream that drops just after an important fill. Production
venues do not let you schedule these, and public test environments are usually
too well-behaved.

`exchange-sandbox` is a small, deterministic venue you run locally or in CI. It
speaks a simple, invented API dialect, keeps state in memory, and lets a test
switch specific failures on and off at runtime through admin endpoints. Fault
selection is driven by a seeded RNG, so a failing test run can be reproduced
exactly.

## Features

**Server** (FastAPI, `exchange_sandbox`)

- Signed REST API for placing, querying and canceling orders, plus a per-key
  WebSocket stream of order updates.
- HMAC-SHA256 signatures over a canonical request string, with a timestamp
  and receive-window check. Errors return a JSON body with a stable `code`.
- An explicit order state machine (`NEW`, `PARTIALLY_FILLED`, `FILLED`,
  `CANCELED`, `EXPIRED`, `REJECTED`). Transitions are validated and terminal
  states are final. All prices and quantities are `decimal.Decimal`.
- Idempotent order placement: repeating a `client_order_id` returns the
  existing order and never books a second one.
- Deterministic matching against an admin-set reference price, with
  `GTC`/`IOC`/`POST_ONLY` time in force and optional partial fills.
- Weight-based fixed-window rate limiting per API key, with an
  `X-Used-Weight` header and `429` + `Retry-After`.
- Runtime fault injection: latency, slow responses, `5xx`, forced `429`,
  *ambiguous accept* (the order is booked, but the client gets a 5xx, a dropped
  connection, or a response held past its timeout), and WebSocket disconnects
  after N messages.

**Client** (`exchange_sandbox.client`)

- Async REST client on `httpx` with signing and a total per-attempt timeout.
- Retries with exponential backoff and full jitter, only for retryable failures.
  It honours `Retry-After`.
- Never resends an order blindly. After an ambiguous result it looks the order up
  by `client_order_id` before deciding whether to resend.
- `OrderStream` WebSocket consumer that reconnects with backoff and resyncs over
  REST to close the gap.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m exchange_sandbox --port 8765
```

Or with Docker:

```bash
docker build -t exchange-sandbox .
docker run --rm -p 8765:8765 exchange-sandbox
```

Interactive OpenAPI docs are served at <http://127.0.0.1:8765/docs>. The default
credentials are `demo-key` / `demo-secret`.

```bash
curl -s http://127.0.0.1:8765/api/v1/time
curl -s http://127.0.0.1:8765/api/v1/instruments
```

## API overview

| Method   | Path                                      | Auth   | Weight | Description                                        |
|----------|-------------------------------------------|--------|--------|----------------------------------------------------|
| `GET`    | `/api/v1/time`                            | none   | -      | Server time in ms                                  |
| `GET`    | `/api/v1/instruments`                     | none   | -      | Instruments, tick/step sizes, reference price      |
| `POST`   | `/api/v1/orders`                          | signed | 1      | Place an order (201 new, 200 idempotent replay)    |
| `GET`    | `/api/v1/orders/{order_id}`               | signed | 1      | Order by venue id                                  |
| `GET`    | `/api/v1/orders/by-client-id/{client_id}` | signed | 1      | Order by client order id                           |
| `GET`    | `/api/v1/orders/open?instrument=`         | signed | 3      | Open orders                                        |
| `DELETE` | `/api/v1/orders/{order_id}`               | signed | 1      | Cancel                                             |
| `WS`     | `/ws/orders`                              | signed | -      | Order updates for the key                          |
| `POST`   | `/admin/price`                            | none   | -      | Set reference price (and liquidity), run matching  |
| `POST`   | `/admin/faults`                           | none   | -      | Replace fault rules and reseed                     |
| `GET`    | `/admin/faults`                           | none   | -      | Current rules and how often each fired             |
| `POST`   | `/admin/reset`                            | none   | -      | Clear orders, faults and rate-limit counters       |
| `GET`    | `/admin/orders`                           | none   | -      | All orders across keys, for assertions             |

The default budget is 50 weight per 10-second window per key
(`--rate-limit`, `--rate-window`).

Admin routes are unauthenticated and never faulted. They exist so tests can
control the venue. Do not expose the sandbox to untrusted networks.

Error responses look like `{"code": "INVALID_SIGNATURE", "message": "..."}`.
The codes are listed in [`errors.py`](src/exchange_sandbox/interfaces/http/errors.py).

### Orders

```json
{
  "instrument": "DEMO-USD",
  "side": "BUY",
  "type": "LIMIT",
  "quantity": "0.5",
  "price": "99.50",
  "time_in_force": "GTC",
  "client_order_id": "my-order-1"
}
```

- `MARKET` orders fill at the reference price. Any remainder that the available
  liquidity cannot fill expires.
- `LIMIT` orders fill at their own price once the reference price crosses
  them: at or below the limit for a buy, at or above it for a sell.
- `IOC` expires whatever does not fill immediately. `POST_ONLY` is `REJECTED` if
  it would fill on arrival.
- `POST /admin/price` with `"liquidity": "0.2"` caps each order at 0.2 per
  matching pass, which produces `PARTIALLY_FILLED` orders. Each price update
  runs one pass, and the liquidity setting lasts until the next update.
- Reusing a `client_order_id` with the same parameters returns the existing
  order (`200`, `X-Idempotent-Replay: true`). Reusing it with different
  parameters is `409 CLIENT_ORDER_ID_CONFLICT`.

Every order has a `version` that increases on each transition. Stream consumers
use it to discard stale updates.

### Signing

Signed requests send `X-API-KEY`, `X-TIMESTAMP` (ms) and `X-SIGNATURE`, plus an
optional `X-RECV-WINDOW` (ms, default 5000). The signature is the hex
HMAC-SHA256 of:

```
<timestamp>\n<METHOD>\n<path>\n<query sorted by key, URL-encoded>\n<raw body>
```

The WebSocket passes `api_key`, `timestamp` and `signature` as query parameters
and is signed like `GET /ws/orders`. The signing code and a fixed test vector
are in [`signing.py`](src/exchange_sandbox/signing.py) and
[`tests/test_signing.py`](tests/test_signing.py).

## Fault injection

A rule matches `"<METHOD> <path>"` with shell-style wildcards. For each request,
the first matching rule that still has budget (`times`) is evaluated, and it
fires with `probability` using the RNG seeded by `seed`. Posting a new config
replaces the old one and resets the RNG.

```bash
SANDBOX=http://127.0.0.1:8765

# Slow venue: every order request waits 2 s before it is handled.
curl -s -X POST $SANDBOX/admin/faults -H 'Content-Type: application/json' -d '{
  "rules": [{"route": "POST /api/v1/orders", "kind": "latency", "delay_ms": 2000}]
}'

# 30% of all API calls fail with 503, reproducibly for seed 42.
curl -s -X POST $SANDBOX/admin/faults -H 'Content-Type: application/json' -d '{
  "seed": 42,
  "rules": [{"route": "* /api/v1/*", "kind": "error", "status": 503, "probability": 0.3}]
}'

# The next two order requests are throttled with Retry-After: 3.
curl -s -X POST $SANDBOX/admin/faults -H 'Content-Type: application/json' -d '{
  "rules": [{"route": "POST /api/v1/orders", "kind": "rate_limit", "retry_after": 3, "times": 2}]
}'

# Ambiguous accept: the order is booked, then the connection is dropped.
# Other modes: "error" (respond 5xx) and "timeout" (hold the response delay_ms).
curl -s -X POST $SANDBOX/admin/faults -H 'Content-Type: application/json' -d '{
  "rules": [{"route": "POST /api/v1/orders", "kind": "ambiguous_accept", "mode": "drop", "times": 1}]
}'

# The next stream connection is closed (code 1012) after 5 order messages.
curl -s -X POST $SANDBOX/admin/faults -H 'Content-Type: application/json' -d '{
  "rules": [{"route": "WS /ws/orders", "kind": "ws_disconnect", "after_messages": 5, "times": 1}]
}'

# Move the market: resting buys at or above 99 fill, at most 0.25 per order per pass.
curl -s -X POST $SANDBOX/admin/price -H 'Content-Type: application/json' \
  -d '{"instrument": "DEMO-USD", "price": "99", "liquidity": "0.25"}'

# Inspect how often each rule fired, then clear everything.
curl -s $SANDBOX/admin/faults
curl -s -X POST $SANDBOX/admin/reset
```

| `kind`             | Effect                                                                 |
|--------------------|------------------------------------------------------------------------|
| `latency`          | Sleep `delay_ms`, then handle normally                                 |
| `error`            | Return `status` (500-599) without handling the request                 |
| `rate_limit`       | Return `429` with `Retry-After: retry_after` without handling          |
| `ambiguous_accept` | Handle the request, then `mode`: `error` / `drop` / `timeout`          |
| `ws_disconnect`    | Close the stream with code 1012 after `after_messages` order messages  |

## Client and recovery design

```python
import asyncio
from exchange_sandbox.client import OrderStream, SandboxClient


async def main() -> None:
    async with SandboxClient("http://127.0.0.1:8765", "demo-key", "demo-secret") as client:
        stream = OrderStream(client, on_update=lambda o: print(o.client_order_id, o.status))
        task = asyncio.create_task(stream.run())
        order = await client.place_order("DEMO-USD", "BUY", "LIMIT", "0.5", "99.50")
        stream.track(order)
        await asyncio.sleep(1)
        task.cancel()


asyncio.run(main())
```

### Retries

Each attempt is bounded by `asyncio.timeout`, which covers the whole exchange
rather than each socket read. What happens next depends on the outcome:

| Outcome                        | Reads / cancel              | `place_order`                  |
|--------------------------------|-----------------------------|--------------------------------|
| 2xx                            | return                      | return                         |
| 4xx (except 429)               | raise `ApiRequestError`     | raise `ApiRequestError`        |
| 429                            | wait `Retry-After`, retry   | wait `Retry-After`, resend     |
| 5xx, timeout, connection error | backoff with jitter, retry  | **ambiguous**: reconcile first |

Backoff is "full jitter": `uniform(0, min(max_delay, base_delay * 2**attempt))`.
A cancel whose response was lost is retried. If the retry returns
`ORDER_NOT_CANCELABLE` and the order is `CANCELED`, the cancel counts as
successful.

### Ambiguous send, then reconcile by client order id

A timeout or 5xx on `POST /orders` does not tell you whether the order exists.
Resending with a fresh id can create a duplicate, and giving up can leave an
order you do not know about. The client therefore:

1. Generates the `client_order_id` once, before the first attempt.
2. On an ambiguous outcome, queries `GET /orders/by-client-id/{id}` (itself
   retried).
3. If the order exists, returns it without resending.
4. If the venue says it does not exist, backs off and resends with the
   **same** id.
5. If the venue cannot be asked, raises `OrderStateUnknown` instead of
   guessing.

Step 4 has a race: the original request can still be in flight on the server
when the lookup runs. The server-side idempotency on `client_order_id` covers
it, because the late original and the resend resolve to one order.
`tests/test_smoke.py` reproduces this over a real socket.

### Reconnect, then resync

`OrderStream` does the following on every connection:

1. Connects, then waits for `{"type": "subscribed"}`. From this point the
   socket buffers updates, so nothing after it is lost.
2. Fetches open orders over REST and applies them.
3. For every order it still holds as open but the venue no longer lists as
   open, it fetches the final state by id. These orders filled or were
   canceled while it was disconnected.
4. Applies stream messages, ignoring any whose `version` is not newer than
   what it already has.

Orders the stream has never seen and that both opened and closed while it was
disconnected are not recovered. Call `stream.track(order)` with the result of
`place_order` so the stream knows about your own orders.

## Architecture

The server follows a small, tactical domain-driven layout. Dependencies point
inwards only: `interfaces` -> `application` -> `domain`. The `infrastructure`
package implements the ports that the inner layers declare, and the composition
root (`state.py`, `app.py`) is the only place that wires concrete adapters
together. Route handlers receive the wired `Sandbox` from `state.py` through a
FastAPI dependency.

| Layer            | Holds                                                                       | May import                            |
|------------------|-----------------------------------------------------------------------------|---------------------------------------|
| `domain`         | Orders, instruments, markets, matching rules, domain events and errors      | the standard library only             |
| `application`    | Use cases (`OrderService`), commands, and the ports it needs                | `domain`                              |
| `infrastructure` | In-memory repositories, the asyncio event bus, rate limiter, fault rules    | `domain`, `application`, libraries    |
| `interfaces`     | FastAPI routes, signature checks, request and response schemas, HTTP errors | all of the above, FastAPI, `state.py` |

Where each concept lives:

- **Order** is the aggregate root (`domain/model.py`). `Order.create` validates
  the terms and books it as `NEW`. `transition` and `fill` enforce the state
  machine, bump `version`, and record an `OrderUpdated` event that holds a
  snapshot of the order.
- **Instrument** is a value object that checks quantity steps and price ticks.
  **Market** pairs it with the current **reference price** and liquidity cap.
- **Matching** (`domain/matching.py`) is a domain service: reference-price
  crossing, **time in force** (`GTC`, `IOC`, `POST_ONLY`), market-order expiry
  and the per-pass liquidity cap that produces partial **fills**.
- **Client order id** idempotency and conflicts are part of the place-order use
  case in `application/services.py`, which also publishes the recorded events.
- Domain code raises `DomainError` subclasses (`domain/errors.py`).
  `interfaces/http/errors.py` maps them to an HTTP status and an `ErrorCode`.
- `signing.py` stays at the top level as a shared kernel, because the client
  uses it too. The client package does not import the server.

`tests/test_architecture.py` parses the domain and application modules and fails
if they import a web framework, `asyncio`, or an outer layer.

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check .
pytest -q --cov
```

The test suite uses `httpx.ASGITransport` for in-process tests and starts uvicorn
on a free port in a background thread for WebSocket and real-socket tests. CI
runs lint and tests on Python 3.11 and 3.12 and builds the Docker image.

```
src/exchange_sandbox/
  domain/
    model.py         Side, OrderType, TimeInForce, OrderStatus, Instrument, Market, Order
    events.py        OrderUpdated
    errors.py        DomainError and its subclasses
    matching.py      reference-price matching and time-in-force rules
    repositories.py  order and market repository protocols
  application/
    commands.py      PlaceOrder
    ports.py         EventPublisher and Clock protocols
    services.py      OrderService: place, cancel, query, reference price, reset
  infrastructure/
    memory.py        in-memory order and market repositories
    event_bus.py     per-key asyncio queues for the order stream
    ratelimit.py     fixed-window weight limiter
    faults.py        fault rules and the seeded injector
  interfaces/http/
    api.py           /api/v1 routes
    admin.py         /admin routes
    stream.py        /ws/orders
    auth.py          signature check and rate-limit dependencies
    middleware.py    ASGI middleware that applies HTTP fault rules
    schemas.py       request bodies and JSON serialisers
    errors.py        ApiError, ErrorCode, domain error mapping
  signing.py         canonical string + HMAC (shared by server and client)
  state.py           settings and the per-app Sandbox (wires the layers)
  app.py             application factory
  client/            resilient REST client and OrderStream
```

## Scope

This is a testing tool, not a trading system. It has a single process, keeps
all state in memory, and has no real order book: fills come from the reference
price. The API dialect is generic and does not imitate any particular venue.

## License

MIT, see [LICENSE](LICENSE).
