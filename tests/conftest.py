from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from swarmforge.app import create_app
from swarmforge.config import load_settings

API_KEY = "k" * 40


def make_client(**env: str) -> TestClient:
    base = {"SWARMFORGE_ENVIRONMENT": "test"}
    base.update({f"SWARMFORGE_{k.upper()}": v for k, v in env.items()})
    return TestClient(create_app(load_settings(base)), raise_server_exceptions=False)


@pytest.fixture
def client() -> TestClient:
    return make_client()


@pytest.fixture
def keyed_client() -> TestClient:
    return make_client(api_key=API_KEY)
