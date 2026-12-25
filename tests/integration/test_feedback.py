import json

from fastapi.testclient import TestClient

from backend.core.config import settings


def _login_seeded(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (settings.data_dir / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200


def _create_kb_admin(server: TestClient, username: str, scope_id: str) -> None:
    server.cookies.clear()
    _login_seeded(server, "admin")
    inv = server.post("/api/v1/admin/invitations", json={"department_id": scope_id}).json()
    server.cookies.clear()
    reg = server.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "display_name": f"管理员-{username}",
            "password": "Password123!",
            "invitation_code": inv["code"],
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["user"]["user_id"]

    server.cookies.clear()
    _login_seeded(server, "admin")
    users = server.get("/api/v1/admin/users?limit=100").json()["items"]
    target = next(u for u in users if u["user_id"] == user_id)
    assert (
        server.patch(
            f"/api/v1/admin/users/{user_id}",
            headers={"X-Revision": str(target["revision"])},
            json={
                "roles": [
                    {"role": "employee"},
                    {"role": "knowledge_admin", "scope_id": scope_id},
                ]
            },
        ).status_code
        == 200
    )


def _login_user(server: TestClient, username: str) -> None:
    server.cookies.clear()
    assert (
        server.post(
            "/api/v1/auth/login", json={"username": username, "password": "Password123!"}
        ).status_code
        == 200
    )


def _ask_turn(server: TestClient, question: str, key: str) -> tuple[str, list[dict]]:
    r = server.post(
        "/api/v1/turns",
        headers={"Idempotency-Key": key},
        json={"question": question},
    )
    assert r.status_code == 200
    turn_id = ""
    parts: list[dict] = []
    event = ""
    for line in r.text.splitlines():
        if line.startswith("event: "):
            event = line[7:].strip()
        elif line.startswith("data: "):
            data = json.loads(line[6:])
            if event == "start":
                turn_id = data["turn_id"]
            elif event == "part":
                parts.append(data)
    assert turn_id
    return turn_id, parts


def test_feedback_dispatch_isolation_reopen_and_resolution(
    server: TestClient, enable_mock_llm: None
) -> None:
    _create_kb_admin(server, "kb_hr_m5", "hr")
    _create_kb_admin(server, "kb_fin_m5", "finance")

    # 1. Employee asks a single-KB HR question and submits feedback
    server.cookies.clear()
    _login_seeded(server, "employee")
    hr_turn_id, hr_parts = _ask_turn(server, "按 RLZY-2026-0034 表 7，申请交给谁？", "m5-single-hr")
    assert hr_parts and hr_parts[0]["citations"]

    r_fb = server.put(
        f"/api/v1/turns/{hr_turn_id}/feedback",
        json={"rating": "unhelpful", "comment": "表 7 时限描述疑似过期"},
    )
    assert r_fb.status_code == 204

    # Other user cannot rate someone else's turn
    server.cookies.clear()
    _login_seeded(server, "hr")
    assert (
        server.put(
            f"/api/v1/turns/{hr_turn_id}/feedback",
            json={"rating": "helpful"},
        ).status_code
        == 404
    )

    # 2. HR kb admin sees item with comment and readable version_ids; Finance kb admin gets 403
    _login_user(server, "kb_fin_m5")
    assert server.get("/api/v1/admin/feedback?kb_id=hr").status_code == 403

    _login_user(server, "kb_hr_m5")
    fb_list = server.get("/api/v1/admin/feedback?kb_id=hr")
    assert fb_list.status_code == 200
    items = fb_list.json()["items"]
    target = next(i for i in items if i.get("comment") == "表 7 时限描述疑似过期")
    assert target["state"] == "open"
    assert target["rating"] == "unhelpful"
    assert target["version_ids"]  # employee-readable RLZY-2026-0034 is readable by kb_hr_m5

    # Resolve with wrong X-Revision -> 409; correct X-Revision -> 200 resolved
    assert (
        server.patch(
            f"/api/v1/admin/feedback/{target['feedback_id']}",
            headers={"X-Revision": str(target["revision"] + 1)},
            json={"state": "resolved", "note": "已核对更新"},
        ).status_code
        == 409
    )
    resolved = server.patch(
        f"/api/v1/admin/feedback/{target['feedback_id']}",
        headers={"X-Revision": str(target["revision"])},
        json={"state": "resolved", "note": "已核对更新"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["state"] == "resolved"
    assert resolved.json()["note"] == "已核对更新"

    # 3. Employee re-submits feedback -> reopens triage item with bumped revision
    server.cookies.clear()
    _login_seeded(server, "employee")
    assert (
        server.put(
            f"/api/v1/turns/{hr_turn_id}/feedback",
            json={"rating": "helpful", "comment": "更新后清楚了"},
        ).status_code
        == 204
    )
    _login_user(server, "kb_hr_m5")
    reopened = next(
        i
        for i in server.get("/api/v1/admin/feedback?kb_id=hr").json()["items"]
        if i["feedback_id"] == target["feedback_id"]
    )
    assert reopened["state"] == "open"
    assert reopened["rating"] == "helpful"
    assert reopened["comment"] == "更新后清楚了"

    # 4. Cross-KB turn feedback dispatches to both KBs WITHOUT leaking cross-KB comment
    server.cookies.clear()
    _login_seeded(server, "employee")
    cross_turn_id, cross_parts = _ask_turn(
        server,
        "两江考勤手册和报销指引的表 1，申请各要多久？",
        "m5-cross-kb",
    )
    kbs_hit = {c["kb_id"] for p in cross_parts for c in p["citations"]}
    assert {"hr", "finance"} <= kbs_hit

    assert (
        server.put(
            f"/api/v1/turns/{cross_turn_id}/feedback",
            json={"rating": "unhelpful", "comment": "跨库敏感评论不应泄露给任一单库"},
        ).status_code
        == 204
    )

    _login_user(server, "kb_hr_m5")
    hr_items = server.get("/api/v1/admin/feedback?kb_id=hr").json()["items"]
    assert not any(i.get("comment") == "跨库敏感评论不应泄露给任一单库" for i in hr_items)

    _login_user(server, "kb_fin_m5")
    fin_items = server.get("/api/v1/admin/feedback?kb_id=finance").json()["items"]
    assert fin_items
    assert not any(i.get("comment") == "跨库敏感评论不应泄露给任一单库" for i in fin_items)

    # 5. Unsupported turn (no KB) accepts feedback (204) without creating triage items
    server.cookies.clear()
    _login_seeded(server, "employee")
    unsup_turn_id, unsup_parts = _ask_turn(server, "帮我提交一下报销单", "m5-unsupported")
    assert unsup_parts and unsup_parts[0]["status"] == "unsupported"
    assert (
        server.put(
            f"/api/v1/turns/{unsup_turn_id}/feedback",
            json={"rating": "helpful"},
        ).status_code
        == 204
    )
