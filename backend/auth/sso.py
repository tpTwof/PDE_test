import base64
import hashlib
import json
from secrets import token_urlsafe
from typing import Protocol
from urllib.parse import urlencode

import httpx

from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.core.schema import Schema


class SsoIdentity(Schema):
    issuer: str
    subject: str
    username: str
    display_name: str
    department_id: str | None = None
    is_active: bool = True


class SsoProvider(Protocol):
    def build_authorize_url(self, state: str, code_challenge: str) -> str: ...

    def exchange_code(self, code: str, code_verifier: str) -> SsoIdentity: ...


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    raw = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}


class OidcSsoProvider:
    def build_authorize_url(self, state: str, code_challenge: str) -> str:
        if not settings.sso_authorize_url or not settings.sso_client_id:
            raise Failure(503, "企业单点登录配置不完整", True)
        params = urlencode(
            {
                "response_type": "code",
                "client_id": settings.sso_client_id,
                "redirect_uri": settings.sso_redirect_uri,
                "scope": settings.sso_scopes,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        sep = "&" if "?" in settings.sso_authorize_url else "?"
        return f"{settings.sso_authorize_url}{sep}{params}"

    def exchange_code(self, code: str, code_verifier: str) -> SsoIdentity:
        if not settings.sso_token_url or not settings.sso_client_id:
            raise Failure(503, "企业单点登录配置不完整", True)
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.sso_redirect_uri,
            "client_id": settings.sso_client_id,
            "code_verifier": code_verifier,
        }
        secret = settings.sso_client_secret.get_secret_value()
        if secret:
            payload["client_secret"] = secret
        try:
            with httpx.Client(timeout=settings.sso_timeout) as client:
                token_resp = client.post(settings.sso_token_url, data=payload)
                if token_resp.status_code != 200:
                    raise Failure(401, "企业身份授权码无效或已过期")
                tokens = token_resp.json()
                claims: dict = {}
                if id_token := tokens.get("id_token"):
                    claims.update(_decode_jwt_payload(id_token))
                if settings.sso_userinfo_url and tokens.get("access_token"):
                    ui_resp = client.get(
                        settings.sso_userinfo_url,
                        headers={"Authorization": f"Bearer {tokens['access_token']}"},
                    )
                    if ui_resp.status_code != 200:
                        raise Failure(401, "获取企业用户信息失败")
                    claims.update(ui_resp.json())
        except Failure:
            raise
        except httpx.HTTPError as exc:
            raise Failure(503, "企业身份服务暂时不可用", True) from exc

        subject = str(claims.get("sub") or "").strip()
        if not subject:
            raise Failure(401, "企业身份响应缺少用户标识")
        issuer = str(claims.get("iss") or settings.sso_issuer or "oidc").strip()
        username = str(claims.get("preferred_username") or claims.get("email") or subject).strip()
        display_name = str(claims.get("name") or username).strip()
        dept = claims.get("department_id") or claims.get("department")
        is_active = bool(claims.get("active", True))
        return SsoIdentity(
            issuer=issuer,
            subject=subject,
            username=username,
            display_name=display_name,
            department_id=str(dept).strip() if dept else None,
            is_active=is_active,
        )


MOCK_AUTHORIZE_PATH = "/api/v1/auth/sso/mock/authorize"

_mock_codes: dict[str, SsoIdentity] = {}


class MockSsoProvider:
    def build_authorize_url(self, state: str, code_challenge: str) -> str:
        base = settings.sso_authorize_url or MOCK_AUTHORIZE_PATH
        params = urlencode(
            {
                "response_type": "code",
                "client_id": settings.sso_client_id or "mock-client",
                "redirect_uri": settings.sso_redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        sep = "&" if "?" in base else "?"
        return f"{base}{sep}{params}"

    def exchange_code(self, code: str, code_verifier: str) -> SsoIdentity:
        if not code_verifier:
            raise Failure(401, "缺少 PKCE 校验码")
        identity = _mock_codes.pop(code, None)
        if identity is None:
            raise Failure(401, "企业身份授权码无效或已过期")
        return identity


def create_mock_code(identity: SsoIdentity) -> str:
    code = token_urlsafe(24)
    _mock_codes[code] = identity
    return code


def register_mock_code(code: str, identity: SsoIdentity) -> None:
    _mock_codes[code] = identity


def clear_mock_codes() -> None:
    _mock_codes.clear()


def get_sso_provider() -> SsoProvider:
    if settings.sso_provider == "mock":
        return MockSsoProvider()
    return OidcSsoProvider()
