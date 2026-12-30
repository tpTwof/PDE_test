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
    DATABASE_URL=" ",
    CHECKPOINTER_URL=" ",
    SSO_ENABLED="false",
    ALLOW_PASSWORD_LOGIN="true",
    ROUTER_LLM_ENABLED="false",
    QUERY_PLAN_MODE="baseline",
    DEEPSEEK_API_KEY="",
    ROUTER_LLM_API_KEY="",
    DEMO_MODE="true",
    ADMIN_PASSWORD="",
    ALLOW_EXTERNAL_QUERY="false",
    COOKIE_SECURE="false",
    EMBEDDING_PROVIDER="disabled",
    RERANKER_ENABLED="false",
    VERIFIER_PROVIDER="local",
    VERIFIER_MODEL="",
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


@pytest.fixture()
def supported_facts(monkeypatch):
    from backend.chat.nodes import answer

    async def supported(question, text, evidence, *, external_authorized, scoped=False):
        return "supported"

    monkeypatch.setattr(answer, "verify", supported)


@pytest.fixture()
def enable_mock_llm(supported_facts, monkeypatch: pytest.MonkeyPatch):
    """Enable external query + document generation flags with a deterministic test LLM double."""
    from sqlalchemy import select, update

    from backend.chat.nodes import answer, intent
    from backend.core.config import settings
    from backend.core.database import database
    from backend.knowledge_base.model import Version
    from tests.mock_llm import mock_structured

    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(intent, "structured", mock_structured)
    monkeypatch.setattr(answer, "structured", mock_structured)
    with database(write=True) as db:
        previous = list(db.execute(select(Version.version_id, Version.can_generate_externally)))
        db.execute(update(Version).values(can_generate_externally=True))
    try:
        yield
    finally:
        with database(write=True) as db:
            for enabled in (False, True):
                ids = [vid for vid, old in previous if old == enabled]
                db.execute(
                    update(Version)
                    .where(Version.version_id.in_(ids))
                    .values(can_generate_externally=enabled)
                )


def sign_in(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (Path(_temp.name) / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200 and r.json()["user_id"] == username
