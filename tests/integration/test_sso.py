from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from backend.auth.sso import SsoIdentity, clear_mock_codes, register_mock_code
from backend.core.config import settings


def _login_seeded(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (settings.data_dir / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200


def _extract_state(location: str) -> str:
    parsed = urlparse(location)
    params = parse_qs(parsed.query)
    assert "code_challenge" in params
    assert params.get("code_challenge_method") == ["S256"]
    return params["state"][0]


def test_sso_disabled_returns_403(server: TestClient) -> None:
    server.cookies.clear()
    orig = settings.sso_enabled
    settings.sso_enabled = False
    try:
        r = server.get("/api/v1/auth/sso", follow_redirects=False)
        assert r.status_code == 403
    finally:
        settings.sso_enabled = orig


def test_sso_login_state_replay_transfer_and_disable_flow(server: TestClient) -> None:
    orig_enabled = settings.sso_enabled
    orig_provider = settings.sso_provider
    orig_pwd = settings.allow_password_login
    settings.sso_enabled = True
    settings.sso_provider = "mock"
    clear_mock_codes()

    try:
        # 1. Start SSO login and receive 302 with state + PKCE
        server.cookies.clear()
        r_start = server.get("/api/v1/auth/sso", follow_redirects=False)
        assert r_start.status_code == 302
        state1 = _extract_state(r_start.headers["location"])

        # 2. Callback exchanges code -> sets sid cookie -> 302 /
        register_mock_code(
            "code-1",
            SsoIdentity(
                issuer="https://corp-idp.example",
                subject="emp-9001",
                username="zhangsan",
                display_name="张三",
                department_id="hr",
                is_active=True,
            ),
        )
        r_cb = server.get(
            f"/api/v1/auth/sso/callback?code=code-1&state={state1}",
            follow_redirects=False,
        )
        assert r_cb.status_code == 302
        assert r_cb.headers["location"] == "/"
        assert "sid" in server.cookies

        me = server.get("/api/v1/auth/me")
        assert me.status_code == 200
        user1 = me.json()
        assert user1["department_id"] == "hr"
        assert user1["display_name"] == "张三"
        assert "ask" in user1["permissions"]
        stable_user_id = user1["user_id"]

        # 3. State cannot be replayed
        r_replay = server.get(
            f"/api/v1/auth/sso/callback?code=code-1&state={state1}",
            follow_redirects=False,
        )
        assert r_replay.status_code == 401

        # 4. Grant hr department_specialist via system_admin, then transfer via SSO to finance
        server.cookies.clear()
        _login_seeded(server, "admin")
        users_resp = server.get("/api/v1/admin/users?limit=100")
        assert users_resp.status_code == 200
        target = next(u for u in users_resp.json()["items"] if u["user_id"] == stable_user_id)
        r_upd = server.patch(
            f"/api/v1/admin/users/{stable_user_id}",
            headers={"X-Revision": str(target["revision"])},
            json={
                "roles": [
                    {"role": "employee"},
                    {"role": "department_specialist", "scope_id": "hr"},
                ]
            },
        )
        assert r_upd.status_code == 200

        server.cookies.clear()
        r_start2 = server.get("/api/v1/auth/sso", follow_redirects=False)
        state2 = _extract_state(r_start2.headers["location"])
        register_mock_code(
            "code-2",
            SsoIdentity(
                issuer="https://corp-idp.example",
                subject="emp-9001",
                username="zhangsan",
                display_name="张三（财务）",
                department_id="finance",
                is_active=True,
            ),
        )
        r_cb2 = server.get(
            f"/api/v1/auth/sso/callback?code=code-2&state={state2}",
            follow_redirects=False,
        )
        assert r_cb2.status_code == 302
        me2 = server.get("/api/v1/auth/me").json()
        assert me2["user_id"] == stable_user_id
        assert me2["department_id"] == "finance"
        assert "hr" not in me2["group_ids"]
        old_sid = server.cookies.get("sid")
        assert old_sid

        # 5. Disabled in IdP revokes existing sessions immediately
        r_start3 = server.get("/api/v1/auth/sso", follow_redirects=False)
        state3 = _extract_state(r_start3.headers["location"])
        register_mock_code(
            "code-3",
            SsoIdentity(
                issuer="https://corp-idp.example",
                subject="emp-9001",
                username="zhangsan",
                display_name="张三（已离职）",
                department_id="finance",
                is_active=False,
            ),
        )
        r_cb3 = server.get(
            f"/api/v1/auth/sso/callback?code=code-3&state={state3}",
            follow_redirects=False,
        )
        assert r_cb3.status_code == 403

        # Previously issued sid is now invalid
        server.cookies.set("sid", old_sid)
        assert server.get("/api/v1/auth/me").status_code == 401

        # 6. Disabling password login blocks /auth/login and /auth/register
        settings.allow_password_login = False
        server.cookies.clear()
        assert (
            server.post(
                "/api/v1/auth/login", json={"username": "employee", "password": "any"}
            ).status_code
            == 403
        )
        assert (
            server.post(
                "/api/v1/auth/register",
                json={
                    "username": "newuser99",
                    "display_name": "新员工",
                    "password": "Password123!",
                    "department_id": "hr",
                },
            ).status_code
            == 403
        )
    finally:
        settings.sso_enabled = orig_enabled
        settings.sso_provider = orig_provider
        settings.allow_password_login = orig_pwd
        clear_mock_codes()
