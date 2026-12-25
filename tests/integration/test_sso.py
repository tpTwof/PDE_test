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


def _extract_sso_error(location: str) -> str:
    parsed = urlparse(location)
    assert parsed.path == "/"
    params = parse_qs(parsed.query)
    return params["sso_error"][0]


def test_auth_config_and_sso_disabled_redirect(server: TestClient) -> None:
    server.cookies.clear()
    orig_sso = settings.sso_enabled
    orig_pwd = settings.allow_password_login
    orig_provider = settings.sso_provider
    try:
        settings.sso_enabled = False
        settings.allow_password_login = True
        cfg = server.get("/api/v1/auth/config")
        assert cfg.status_code == 200
        assert cfg.json() == {"sso_enabled": False, "allow_password_login": True}

        r = server.get("/api/v1/auth/sso", follow_redirects=False)
        assert r.status_code == 302
        assert _extract_sso_error(r.headers["location"]) == "not_enabled"

        assert (
            server.get(
                "/api/v1/auth/sso/mock/authorize?state=abc", follow_redirects=False
            ).status_code
            == 404
        )

        settings.sso_enabled = True
        settings.allow_password_login = False
        settings.sso_provider = "oidc"
        cfg2 = server.get("/api/v1/auth/config")
        assert cfg2.status_code == 200
        assert cfg2.json() == {"sso_enabled": True, "allow_password_login": False}
        assert (
            server.get(
                "/api/v1/auth/sso/mock/authorize?state=abc", follow_redirects=False
            ).status_code
            == 404
        )
    finally:
        settings.sso_enabled = orig_sso
        settings.allow_password_login = orig_pwd
        settings.sso_provider = orig_provider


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
            state=state1,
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
        assert r_replay.status_code == 302
        assert _extract_sso_error(r_replay.headers["location"]) == "state_invalid"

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
            state=state2,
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
            state=state3,
        )
        r_cb3 = server.get(
            f"/api/v1/auth/sso/callback?code=code-3&state={state3}",
            follow_redirects=False,
        )
        assert r_cb3.status_code == 302
        assert _extract_sso_error(r_cb3.headers["location"]) == "disabled"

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


def test_mock_idp_interactive_login_and_cancel_flow(server: TestClient) -> None:
    orig_enabled = settings.sso_enabled
    orig_provider = settings.sso_provider
    orig_auth_url = settings.sso_authorize_url
    settings.sso_enabled = True
    settings.sso_provider = "mock"
    settings.sso_authorize_url = ""
    clear_mock_codes()
    try:
        server.cookies.clear()
        r_start = server.get("/api/v1/auth/sso", follow_redirects=False)
        assert r_start.status_code == 302
        loc = r_start.headers["location"]
        assert loc.startswith("/api/v1/auth/sso/mock/authorize?")
        state = _extract_state(loc)

        # Render interactive Mock IdP HTML page
        r_page = server.get(loc, follow_redirects=False)
        assert r_page.status_code == 200
        assert "模拟企业统一身份认证" in r_page.text
        assert "系统管理员 · Admin（SSO）" in r_page.text
        assert 'name="state"' in r_page.text
        assert 'name="role"' in r_page.text

        # Submit form as active employee -> callback -> sid issued
        r_submit = server.post(
            "/api/v1/auth/sso/mock/authorize",
            data={
                "state": state,
                "subject": "emp-mock-77",
                "username": "mockuser",
                "display_name": "模拟员工",
                "department_id": "hr",
                "is_active": "true",
                "action": "approve",
            },
            headers={"Origin": "http://testserver"},
            follow_redirects=False,
        )
        assert r_submit.status_code == 302
        cb_loc = r_submit.headers["location"]
        assert cb_loc.startswith("/api/v1/auth/sso/callback?")

        r_cb = server.get(cb_loc, follow_redirects=False)
        assert r_cb.status_code == 302
        assert r_cb.headers["location"] == "/"
        assert "sid" in server.cookies

        me = server.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["display_name"] == "模拟员工"
        assert me.json()["department_id"] == "hr"

        # Submit form as SSO system_admin -> callback -> has manage_users permission
        server.cookies.clear()
        r_admin_start = server.get("/api/v1/auth/sso", follow_redirects=False)
        assert r_admin_start.status_code == 302
        admin_state = _extract_state(r_admin_start.headers["location"])
        r_admin_submit = server.post(
            "/api/v1/auth/sso/mock/authorize",
            data={
                "state": admin_state,
                "subject": "emp-admin-001",
                "username": "sso_admin",
                "display_name": "系统管理员（SSO）",
                "department_id": "",
                "is_active": "true",
                "role": "system_admin",
                "action": "approve",
            },
            headers={"Origin": "http://testserver"},
            follow_redirects=False,
        )
        assert r_admin_submit.status_code == 302
        r_admin_cb = server.get(r_admin_submit.headers["location"], follow_redirects=False)
        assert r_admin_cb.status_code == 302
        admin_me = server.get("/api/v1/auth/me")
        assert admin_me.status_code == 200
        assert "manage_users" in admin_me.json()["permissions"]
        assert server.get("/api/v1/admin/users?limit=10").status_code == 200

        # Cancel flow redirects to /?sso_error=cancelled
        server.cookies.clear()
        r_start2 = server.get("/api/v1/auth/sso", follow_redirects=False)
        state2 = _extract_state(r_start2.headers["location"])
        r_cancel = server.post(
            "/api/v1/auth/sso/mock/authorize",
            data={"state": state2, "action": "cancel"},
            headers={"Origin": "http://testserver"},
            follow_redirects=False,
        )
        assert r_cancel.status_code == 302
        r_cancel_cb = server.get(r_cancel.headers["location"], follow_redirects=False)
        assert r_cancel_cb.status_code == 302
        assert _extract_sso_error(r_cancel_cb.headers["location"]) == "cancelled"

        # Missing code on callback redirects to code_invalid
        r_missing = server.get("/api/v1/auth/sso/callback", follow_redirects=False)
        assert r_missing.status_code == 302
        assert _extract_sso_error(r_missing.headers["location"]) == "code_invalid"
    finally:
        settings.sso_enabled = orig_enabled
        settings.sso_provider = orig_provider
        settings.sso_authorize_url = orig_auth_url
        clear_mock_codes()
