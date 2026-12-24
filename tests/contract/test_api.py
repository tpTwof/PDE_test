import pytest
from fastapi.testclient import TestClient

from backend.core.schema import new_id


@pytest.mark.parametrize(
    "body",
    [
        {"question": "  "},
        {"question": "查询", "conversation_id": None},
        {"question": "a", "kb_ids": ["hr"]},
        {"question": "x" * 2001},
    ],
)
def test_unknown(client: TestClient, body: dict) -> None:
    r = client.post("/api/v1/turns", headers={"Idempotency-Key": new_id()}, json=body)
    assert r.status_code == 422 and r.json()["request_id"] == r.headers["x-request-id"]


def test_login(client: TestClient) -> None:
    assert client.get("/api/v1/auth/me").status_code == 200
    assert (
        client.post("/api/v1/auth/logout", headers={"Origin": "https://example.com"}).status_code
        == 403
    )
    assert client.post("/api/v1/turns", json={"question": "test"}).status_code == 422
    assert client.get("/api/v1/conversations?limit=0").status_code == 422
    assert client.get("/api/v1/conversations?role=admin").status_code == 422
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login", json={"username": "missing", "password": "test"}
        ).status_code
        == 401
    )
