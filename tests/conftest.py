import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Set a private database before importing application code.
_temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(
    DATA_DIR=_temp.name,
    DEMO_MODE="true",
    ADMIN_PASSWORD="",
    ALLOW_EXTERNAL_QUERY="false",
    COOKIE_SECURE="false",
    EMBEDDING_PROVIDER="disabled",
)


@pytest.fixture(scope="session")
def server() -> Iterator[TestClient]:
    from backend.core.database import engine
    from backend.knowledge_base.ingestion.__main__ import main
    from backend.main import app

    main()
    with TestClient(app, headers={"origin": "http://testserver"}) as client:
        yield client
    engine.dispose()
    _temp.cleanup()


@pytest.fixture()
def client(server: TestClient) -> TestClient:
    server.cookies.clear()
    sign_in(server, "employee")
    return server


def sign_in(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (Path(_temp.name) / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200 and r.json()["user_id"] == username
