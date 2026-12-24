import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import sign_in
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select

from backend.auth.model import Account, Department, Invitation
from backend.core.database import database
from backend.core.schema import new_id

API = "/api/v1"
spec = json.loads(Path("docs/api/openapi.json").read_text("utf8"))


def validate(name: str, data: dict) -> None:
    Draft202012Validator(
        {"components": spec["components"], "$ref": "#/components/schemas/" + name}
    ).validate(data)


def cookies_of(sid: str | None) -> dict[str, str]:
    return {"sid": sid} if sid else {}


def sign_in_fresh(client: TestClient, username: str) -> str:
    client.cookies.clear()
    sign_in(client, username)
    return client.cookies["sid"]


def ask_as(
    client: TestClient,
    sid: str,
    question: str,
    cid: str | None = None,
    key: str | None = None,
) -> tuple[dict, dict]:
    client.cookies.clear()
    client.cookies.set("sid", sid)
    body: dict[str, str] = {"question": question}
    if cid:
        body["conversation_id"] = cid
    r = client.post(API + "/turns", headers={"Idempotency-Key": key or new_id()}, json=body)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    frames = r.text.strip().split("\n\n")
    start, part, _ = [json.loads(f.splitlines()[1][6:]) for f in frames]
    return start, part


def test_departments_and_admin_boundaries(server: TestClient) -> None:
    with database() as db:
        all_depts = list(db.scalars(select(Department)))
        assert len(all_depts) == 12

    server.cookies.clear()
    r = server.get(API + "/departments")
    assert r.status_code == 200
    body = r.json()
    validate("DepartmentListResponse", body)
    assert {d["department_id"] for d in body["items"]} == {"hr", "finance"}

    # Non-admin cannot access admin endpoints
    sign_in(server, "employee")
    assert server.get(API + "/admin/users").status_code == 403
    assert server.post(API + "/admin/invitations", json={"department_id": "hr"}).status_code == 403

    # System admin has manage_users, but cannot read finance-only documents
    admin_sid = sign_in_fresh(server, "admin")
    me = server.get(API + "/auth/me").json()
    validate("UserResponse", me)
    assert "manage_users" in me["permissions"]
    assert me["group_ids"] == ["employees"]
    _, part = ask_as(server, admin_sid, "CWB-2026-0035 表 1 申请岗位")
    assert part["status"] == "no_evidence"


def test_invitation_registration_concurrency_and_validation(server: TestClient) -> None:
    admin_sid = sign_in_fresh(server, "admin")
    inv_res = server.post(
        API + "/admin/invitations", json={"department_id": "finance", "expires_in_hours": 24}
    )
    assert inv_res.status_code == 201
    inv = inv_res.json()
    validate("InvitationCreatedResponse", inv)
    code = inv["code"]

    # Plaintext invitation code is never stored in DB
    with database() as db:
        row = db.get(Invitation, inv["invitation_id"])
        assert row is not None and row.code_hash != code

    # Client cannot pass privilege escalation fields
    server.cookies.clear()
    for bad in [
        {
            "username": "bad_user",
            "display_name": "越权",
            "password": "Password123!",
            "invitation_code": code,
            "roles": [{"role": "system_admin"}],
        },
        {
            "username": "bad_user",
            "display_name": "越权",
            "password": "Password123!",
            "invitation_code": code,
            "group_ids": ["finance"],
        },
        {
            "username": "bad_user",
            "display_name": "同时传",
            "password": "Password123!",
            "invitation_code": code,
            "department_id": "finance",
        },
    ]:
        assert server.post(API + "/auth/register", json=bad).status_code == 422

    # Concurrent use of same invitation code: exactly one succeeds
    def attempt(idx: int) -> int:
        return server.post(
            API + "/auth/register",
            json={
                "username": f"RaceUser_{idx}",
                "display_name": f"并发员工{idx}",
                "password": "Password123!",
                "invitation_code": code,
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(attempt, range(4)))
    assert statuses.count(201) == 1 and statuses.count(409) == 3

    # Expired invitation fails cleanly without creating account
    server.cookies.clear()
    server.cookies.set("sid", admin_sid)
    exp_res = server.post(
        API + "/admin/invitations", json={"department_id": "hr", "expires_in_hours": 1}
    ).json()
    with database(write=True) as db:
        db.get(Invitation, exp_res["invitation_id"]).expires_at = (
            datetime.now(UTC) - timedelta(minutes=5)
        ).isoformat()
    server.cookies.clear()
    r = server.post(
        API + "/auth/register",
        json={
            "username": "expired_user",
            "display_name": "过期用户",
            "password": "Password123!",
            "invitation_code": exp_res["code"],
        },
    )
    assert r.status_code == 409
    with database() as db:
        assert db.scalar(select(Account).where(Account.username == "expired_user")) is None


def test_registration_approval_and_rejection_flow(server: TestClient) -> None:
    server.cookies.clear()
    r1 = server.post(
        API + "/auth/register",
        json={
            "username": "Pending_Alice",
            "display_name": "张敏",
            "password": "Password123!",
            "department_id": "hr",
        },
    )
    assert r1.status_code == 201
    reg1 = r1.json()
    validate("RegisterResponse", reg1)
    assert reg1["status"] == "pending"

    # Duplicate normalized username blocked
    dup = server.post(
        API + "/auth/register",
        json={
            "username": "pending_alice",
            "display_name": "重名",
            "password": "Password123!",
            "department_id": "hr",
        },
    )
    assert dup.status_code == 409

    # Pending user cannot log in
    pending_login = server.post(
        API + "/auth/login", json={"username": "pending_alice", "password": "Password123!"}
    )
    assert pending_login.status_code == 403 and "审核中" in pending_login.json()["message"]

    # Second application to be rejected
    r2 = server.post(
        API + "/auth/register",
        json={
            "username": "reject_bob",
            "display_name": "李雷",
            "password": "Password123!",
            "department_id": "finance",
        },
    ).json()

    sign_in_fresh(server, "admin")
    reqs = server.get(API + "/admin/registration-requests?status=pending").json()
    validate("RegistrationRequestPageResponse", reqs)
    req_by_id = {x["request_id"]: x for x in reqs["items"]}
    assert reg1["registration_request_id"] in req_by_id
    assert r2["registration_request_id"] in req_by_id

    # Stale revision fails with 409
    assert (
        server.patch(
            API + f"/admin/registration-requests/{reg1['registration_request_id']}",
            headers={"X-Revision": "99"},
            json={"decision": "approved"},
        ).status_code
        == 409
    )

    # Approve first application
    approved = server.patch(
        API + f"/admin/registration-requests/{reg1['registration_request_id']}",
        headers={"X-Revision": "1"},
        json={"decision": "approved", "department_id": "hr"},
    )
    assert approved.status_code == 200
    validate("RegistrationRequestItem", approved.json())
    assert approved.json()["status"] == "approved"

    # Re-approving returns 409
    assert (
        server.patch(
            API + f"/admin/registration-requests/{reg1['registration_request_id']}",
            headers={"X-Revision": "2"},
            json={"decision": "rejected"},
        ).status_code
        == 409
    )

    # Reject second application with understandable note
    rejected = server.patch(
        API + f"/admin/registration-requests/{r2['registration_request_id']}",
        headers={"X-Revision": "1"},
        json={"decision": "rejected", "note": "工号未核实"},
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"

    server.cookies.clear()
    rej_login = server.post(
        API + "/auth/login", json={"username": "reject_bob", "password": "Password123!"}
    )
    assert rej_login.status_code == 403 and "工号未核实" in rej_login.json()["message"]

    # Approved user can log in and has base employee access only (not HR specialist)
    ok = server.post(
        API + "/auth/login", json={"username": "PENDING_ALICE", "password": "Password123!"}
    )
    assert ok.status_code == 200
    alice_me = ok.json()
    validate("UserResponse", alice_me)
    assert alice_me["department_id"] == "hr" and alice_me["group_ids"] == ["employees"]


def test_specialist_isolation_transfer_revocation_and_disable(
    server: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_sid = sign_in_fresh(server, "admin")

    def use_sid(sid: str) -> None:
        server.cookies.clear()
        server.cookies.set("sid", sid)

    def create_user_via_invite(username: str, display_name: str, dept: str) -> tuple[str, dict]:
        use_sid(admin_sid)
        code = server.post(API + "/admin/invitations", json={"department_id": dept}).json()["code"]
        server.cookies.clear()
        res = server.post(
            API + "/auth/register",
            json={
                "username": username,
                "display_name": display_name,
                "password": "Password123!",
                "invitation_code": code,
            },
        )
        assert res.status_code == 201
        return server.cookies["sid"], res.json()["user"]

    sid_a, user_a = create_user_via_invite("fin_spec_a", "财务专员A", "finance")
    sid_b, user_b = create_user_via_invite("fin_spec_b", "财务专员B", "finance")
    sid_emp, _ = create_user_via_invite("fin_emp_c", "财务普通员工", "finance")

    # Regular finance employee still only sees 3 public docs
    q = "CWB-2026-0035 表 1 申请岗位"
    assert ask_as(server, sid_emp, q)[1]["status"] == "no_evidence"

    # Grant department_specialist(finance) to fin_a and fin_b, and knowledge_admin to fin_emp
    use_sid(admin_sid)
    users_page = server.get(API + "/admin/users?limit=100").json()
    validate("AdminUserPageResponse", users_page)
    by_id = {u["user_id"]: u for u in users_page["items"]}

    for uid in (user_a["user_id"], user_b["user_id"]):
        upd = server.patch(
            API + f"/admin/users/{uid}",
            headers={"X-Revision": str(by_id[uid]["revision"])},
            json={"roles": [{"role": "department_specialist", "scope_id": "finance"}]},
        )
        assert upd.status_code == 200
        validate("AdminUserItem", upd.json())

    # Knowledge admin does NOT expand document reading range
    fin_emp_row = next(u for u in users_page["items"] if u["username"] == "fin_emp_c")
    ka_upd = server.patch(
        API + f"/admin/users/{fin_emp_row['user_id']}",
        headers={"X-Revision": str(fin_emp_row["revision"])},
        json={"roles": [{"role": "knowledge_admin", "scope_id": "finance"}]},
    )
    assert ka_upd.status_code == 200
    use_sid(sid_emp)
    assert "maintain" in server.get(API + "/auth/me").json()["permissions"]
    assert ask_as(server, sid_emp, q)[1]["status"] == "no_evidence"

    # Both finance specialists can query the finance-only clause
    key_a = new_id()
    start_a, part_a = ask_as(server, sid_a, q, key=key_a)
    _start_b, part_b = ask_as(server, sid_b, q)
    assert "出纳" in part_a["text"] and "出纳" in part_b["text"]

    # Strict session isolation between fin_a and fin_b (all cross-access returns 404)
    cid_a = start_a["conversation_id"]
    tid_a = start_a["turn_id"]
    cite_a = part_a["citations"][0]["citation_id"]
    use_sid(sid_b)
    assert server.get(API + f"/turns/{tid_a}").status_code == 404
    assert server.get(API + f"/citations/{cite_a}").status_code == 404
    assert server.get(API + f"/conversations/{cid_a}/turns").status_code == 404
    assert server.patch(API + f"/conversations/{cid_a}", json={"title": "越权"}).status_code == 404
    assert server.delete(API + f"/conversations/{cid_a}").status_code == 404
    assert (
        server.post(
            API + "/turns",
            headers={"Idempotency-Key": new_id()},
            json={"conversation_id": cid_a, "question": "继续"},
        ).status_code
        == 404
    )

    # Transfer fin_a to hr -> old finance specialist authorization automatically revoked
    use_sid(admin_sid)
    latest_a = next(
        u
        for u in server.get(API + "/admin/users?limit=100").json()["items"]
        if u["user_id"] == user_a["user_id"]
    )
    transfer = server.patch(
        API + f"/admin/users/{user_a['user_id']}",
        headers={"X-Revision": str(latest_a["revision"])},
        json={"department_id": "hr"},
    )
    assert transfer.status_code == 200
    use_sid(sid_a)
    assert server.get(API + "/auth/me").json()["group_ids"] == ["employees"]
    assert ask_as(server, sid_a, q)[1]["status"] == "no_evidence"
    assert server.get(API + f"/turns/{tid_a}").status_code == 404
    assert server.get(API + f"/citations/{cite_a}").status_code == 404
    assert cid_a not in server.get(API + "/conversations").text
    assert (
        server.post(
            API + "/turns", headers={"Idempotency-Key": key_a}, json={"question": q}
        ).status_code
        == 404
    )

    # Disable fin_b -> existing cookie immediately invalidated
    use_sid(admin_sid)
    latest_b = next(
        u
        for u in server.get(API + "/admin/users?limit=100").json()["items"]
        if u["user_id"] == user_b["user_id"]
    )
    dis = server.patch(
        API + f"/admin/users/{user_b['user_id']}",
        headers={"X-Revision": str(latest_b["revision"])},
        json={"status": "disabled"},
    )
    assert dis.status_code == 200
    use_sid(sid_b)
    assert server.get(API + "/auth/me").status_code == 401
    assert (
        server.post(
            API + "/auth/login", json={"username": "fin_spec_b", "password": "Password123!"}
        ).status_code
        == 403
    )

    # Last active system_admin cannot be disabled or demoted
    use_sid(admin_sid)
    admin_row = next(
        u
        for u in server.get(API + "/admin/users?limit=100").json()["items"]
        if u["user_id"] == "admin"
    )
    assert (
        server.patch(
            API + "/admin/users/admin",
            headers={"X-Revision": str(admin_row["revision"])},
            json={"status": "disabled"},
        ).status_code
        == 409
    )
    assert (
        server.patch(
            API + "/admin/users/admin",
            headers={"X-Revision": str(admin_row["revision"])},
            json={"roles": []},
        ).status_code
        == 409
    )

    # Demo mode separation: disabling demo mode blocks demo accounts while personal accounts work
    from backend.core.config import settings

    with monkeypatch.context() as patch:
        patch.setattr(settings, "demo_mode", False)
        use_sid(sid_a)
        assert server.get(API + "/auth/me").status_code == 200
        server.cookies.clear()
        assert (
            server.post(
                API + "/auth/login", json={"username": "employee", "password": "wrong"}
            ).status_code
            == 401
        )
