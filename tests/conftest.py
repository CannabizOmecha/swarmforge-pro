from __future__ import annotations

import asyncio

import httpx
import pytest

from swarmforge.app import create_app
from swarmforge.config import load_settings

API_KEY = "k" * 40


class SyncASGIClient:
    """Small synchronous facade over HTTPX's ASGI transport.

    This avoids Starlette's deprecated httpx-backed TestClient while keeping
    the existing sync pytest style. The app has no lifespan-managed resources.
    """

    def __init__(self, app, *, base_url: str = "http://testserver",
                 raise_server_exceptions: bool = False):
        self.app = app
        self.base_url = base_url
        self.raise_server_exceptions = raise_server_exceptions

    def request(self, method: str, url: str, **kwargs):
        async def send():
            transport = httpx.ASGITransport(
                app=self.app,
                raise_app_exceptions=self.raise_server_exceptions,
            )
            async with httpx.AsyncClient(
                transport=transport, base_url=self.base_url
            ) as client:
                return await client.request(method, url, **kwargs)

        return asyncio.run(send())

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def head(self, url: str, **kwargs):
        return self.request("HEAD", url, **kwargs)


def make_client(**env: str) -> SyncASGIClient:
    base = {"SWARMFORGE_ENVIRONMENT": "test"}
    base.update({f"SWARMFORGE_{k.upper()}": v for k, v in env.items()})
    return SyncASGIClient(create_app(load_settings(base)))


@pytest.fixture
def client() -> SyncASGIClient:
    return make_client()


@pytest.fixture
def keyed_client() -> SyncASGIClient:
    return make_client(api_key=API_KEY)
