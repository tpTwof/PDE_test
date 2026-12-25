import base64
import hashlib
from functools import lru_cache
from secrets import compare_digest, token_urlsafe
from threading import Lock
from time import monotonic
from typing import Protocol
from urllib.parse import urlencode

import httpx
import jwt
from pydantic import BaseModel, Field, StrictBool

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
    roles: list[str] = Field(default_factory=list)


class SsoProvider(Protocol):
    def build_authorize_url(self, state: str, code_challenge: str) -> str: ...

    def exchange_code(self, code: str, code_verifier: str) -> SsoIdentity: ...


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class _Tokens(BaseModel):
    id_token: str = Field(min_length=1)
    access_token: str = Field(min_length=1)


class _Profile(BaseModel):
    sub: str = Field(min_length=1)
    preferred_username: str | None = None
    email: str | None = None
    name: str | None = None
    department_id: str | None = None
    department: str | None = None
    active: StrictBool = True
    roles: list[str] | str = Field(default_factory=list)


@lru_cache(maxsize=4)
def _jwks(url: str, timeout: float) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, timeout=timeout)


def _require_oidc_config() -> None:
    endpoints = [
        settings.sso_issuer,
        settings.sso_token_url,
        settings.sso_authorize_url,
        settings.sso_jwks_url,
    ]
    if settings.sso_userinfo_url:
        endpoints.append(settings.sso_userinfo_url)
    if not settings.sso_client_id or not all(url.startswith("https://") for url in endpoints):
        raise Failure(503, "企业单点登录配置不完整")


def _verified_claims(token: str) -> dict:
    key = _jwks(settings.sso_jwks_url, settings.sso_timeout).get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        key.key,
        algorithms=["RS256"],
        issuer=settings.sso_issuer,
        audience=settings.sso_client_id,
        options={"require": ["exp", "iat", "aud", "iss", "sub"]},
    )
    aud = claims["aud"]
    if ("azp" in claims or (isinstance(aud, list) and len(aud) > 1)) and claims.get(
        "azp"
    ) != settings.sso_client_id:
        raise Failure(401, "企业身份令牌客户端不匹配")
    return claims


class OidcSsoProvider:
    def build_authorize_url(self, state: str, code_challenge: str) -> str:
        _require_oidc_config()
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
        _require_oidc_config()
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
                tokens = _Tokens.model_validate(token_resp.json())
                claims = _verified_claims(tokens.id_token)
                if settings.sso_userinfo_url:
                    ui_resp = client.get(
                        settings.sso_userinfo_url,
                        headers={"Authorization": f"Bearer {tokens.access_token}"},
                    )
                    if ui_resp.status_code != 200:
                        raise Failure(401, "获取企业用户信息失败")
                    info = _Profile.model_validate(ui_resp.json())
                    if info.sub != claims["sub"]:
                        raise Failure(401, "企业身份主体不一致")
                    claims.update(info.model_dump(exclude_unset=True))
                profile = _Profile.model_validate(claims)
        except (httpx.HTTPError, jwt.PyJWKClientConnectionError) as exc:
            raise Failure(503, "企业身份服务暂时不可用") from exc
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError) as exc:
            raise Failure(401, "企业身份响应无效") from exc

        if not profile.sub.strip():
            raise Failure(401, "企业身份响应缺少用户标识")
        username = (profile.preferred_username or profile.email or profile.sub).strip()
        roles = profile.roles.split(",") if isinstance(profile.roles, str) else profile.roles
        return SsoIdentity(
            issuer=settings.sso_issuer,
            subject=profile.sub,
            username=username,
            display_name=(profile.name or username).strip(),
            department_id=profile.department_id or profile.department,
            is_active=profile.active,
            roles=[r.strip() for r in roles if r.strip()],
        )


MOCK_AUTHORIZE_PATH = "/api/v1/auth/sso/mock/authorize"

_mock_lock = Lock()
_mock_requests: dict[str, tuple[float, str]] = {}
_mock_codes: dict[str, tuple[float, str, SsoIdentity]] = {}


class MockSsoProvider:
    def build_authorize_url(self, state: str, code_challenge: str) -> str:
        with _mock_lock:
            now = monotonic()
            for cache in (_mock_requests, _mock_codes):
                for key in list(cache):
                    if cache[key][0] <= now:
                        del cache[key]
            _mock_requests[state] = (now + 600, code_challenge)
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
        with _mock_lock:
            item = _mock_codes.pop(code, None)
        if item is None or item[0] <= monotonic():
            raise Failure(401, "企业身份授权码无效或已过期")
        if not compare_digest(item[1], pkce_challenge(code_verifier)):
            raise Failure(401, "PKCE 校验失败")
        return item[2]


def create_mock_code(identity: SsoIdentity, state: str) -> str:
    code = token_urlsafe(24)
    register_mock_code(code, identity, state)
    return code


def register_mock_code(code: str, identity: SsoIdentity, state: str) -> None:
    with _mock_lock:
        request = _mock_requests.pop(state, None)
        if not request or request[0] <= monotonic():
            raise Failure(401, "企业登录状态无效或已过期")
        _mock_codes[code] = (*request, identity)


def clear_mock_codes() -> None:
    with _mock_lock:
        _mock_requests.clear()
        _mock_codes.clear()


def get_sso_provider() -> SsoProvider:
    if settings.sso_provider == "mock":
        return MockSsoProvider()
    return OidcSsoProvider()
