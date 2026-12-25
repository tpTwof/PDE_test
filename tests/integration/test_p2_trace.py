import json
from pathlib import Path

import pytest
from conftest import sign_in

pytestmark = pytest.mark.usefixtures("enable_mock_llm")
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from backend.core.schema import new_id

API = "/api/v1"
spec = json.loads(Path("docs/api/openapi.json").read_text("utf8"))


def validate(name: str, data: dict) -> None:
    Draft202012Validator(
        {"components": spec["components"], "$ref": "#/components/schemas/" + name}
    ).validate(data)


def ask_once(client: TestClient, q: str) -> tuple[dict, list[dict]]:
    r = client.post(API + "/turns", headers={"Idempotency-Key": new_id()}, json={"question": q})
    assert r.status_code == 200
    frames = r.text.strip().split("\n\n")
    events = [(f.splitlines()[0][7:], json.loads(f.splitlines()[1][6:])) for f in frames]
    start = events[0][1]
    parts = [data for name, data in events[1:-1] if name == "part"]
    return start, parts


def test_evaluator_role_and_trace_endpoint(server: TestClient) -> None:
    # 1. Employee without trace permission gets 403 on trace endpoint
    server.cookies.clear()
    sign_in(server, "employee")
    start, _ = ask_once(server, "两江考勤手册和报销指引的表 1，申请各要多久？")
    turn_id = start["turn_id"]
    assert server.get(f"{API}/turns/{turn_id}/trace").status_code == 403

    # 2. Admin grants evaluator role to employee (without expanding read groups)
    server.cookies.clear()
    sign_in(server, "admin")
    users = server.get(API + "/admin/users").json()["items"]
    emp = next(u for u in users if u["user_id"] == "employee")
    # Reject evaluator with scope_id
    bad = server.patch(
        f"{API}/admin/users/employee",
        headers={"X-Revision": str(emp["revision"])},
        json={"roles": [{"role": "evaluator", "scope_id": "finance"}]},
    )
    assert bad.status_code == 422

    updated = server.patch(
        f"{API}/admin/users/employee",
        headers={"X-Revision": str(emp["revision"])},
        json={"roles": [{"role": "evaluator"}]},
    )
    assert updated.status_code == 200
    validate("AdminUserItem", updated.json())
    new_rev = updated.json()["revision"]

    try:
        # 3. Employee now has trace permission, still only employees group (cannot read finance-only doc)
        server.cookies.clear()
        sign_in(server, "employee")
        me = server.get(API + "/auth/me").json()
        validate("UserResponse", me)
        assert "trace" in me["permissions"]
        assert me["group_ids"] == ["employees"]
        _, denied_parts = ask_once(server, "CWB-2026-0035 表 1 申请岗位")
        assert denied_parts[0]["status"] == "no_evidence"

        # 4. Can inspect own multi-part turn trace
        trace_res = server.get(f"{API}/turns/{turn_id}/trace")
        assert trace_res.status_code == 200
        trace_body = trace_res.json()
        validate("RetrievalTraceResponse", trace_body)
        assert trace_body["turn_id"] == turn_id
        assert [p["part_no"] for p in trace_body["parts"]] == [1, 2]
        assert any(h["is_cited"] for h in trace_body["parts"][0]["hits"])

        # 5. Cannot inspect another user's turn trace (404)
        server.cookies.clear()
        sign_in(server, "finance")
        fin_start, _ = ask_once(server, "CWB-2026-0035 表 1 申请岗位")
        fin_turn_id = fin_start["turn_id"]
        server.cookies.clear()
        sign_in(server, "employee")
        assert server.get(f"{API}/turns/{fin_turn_id}/trace").status_code == 404
    finally:
        # Restore employee roles
        server.cookies.clear()
        sign_in(server, "admin")
        restore = server.patch(
            f"{API}/admin/users/employee",
            headers={"X-Revision": str(new_rev)},
            json={"roles": []},
        )
        assert restore.status_code == 200
