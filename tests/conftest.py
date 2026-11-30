from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

from exchange_sandbox.app import create_app
from exchange_sandbox.state import Sandbox, Settings
from helpers import TEST_KEYS, LiveServer


@pytest.fixture
def settings() -> Settings:
    return Settings(api_keys=dict(TEST_KEYS), rate_limit=1_000)


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def sandbox(app: FastAPI) -> Sandbox:
    sandbox: Sandbox = app.state.sandbox
    return sandbox


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://sandbox") as client:
        yield client


@pytest.fixture
def live_server(app: FastAPI) -> Iterator[LiveServer]:
    with LiveServer(app) as server:
        yield server
