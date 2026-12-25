from time import time
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from backend.auth import sso
from backend.core.config import settings
from backend.core.exceptions import Failure


def test_mock_code_is_bound_and_single_use():
    provider = sso.MockSsoProvider()
    provider.build_authorize_url("state", sso.pkce_challenge("correct"))
    identity = sso.SsoIdentity(issuer="mock", subject="one", username="one", display_name="One")
    code = sso.create_mock_code(identity, "state")
    with pytest.raises(Failure, match="PKCE"):
        provider.exchange_code(code, "other")
    with pytest.raises(Failure):
        provider.exchange_code(code, "correct")


def test_oidc_identity_validation(monkeypatch):
    issuer = "https://id.example"
    for field in ("authorize_url", "jwks_url", "token_url", "userinfo_url"):
        monkeypatch.setattr(settings, "sso_" + field, issuer + "/" + field)
    monkeypatch.setattr(settings, "sso_client_id", "app")
    monkeypatch.setattr(settings, "sso_issuer", issuer)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        jwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda self, token: SimpleNamespace(key=key.public_key()),
    )
    now = int(time())
    claims = {"iss": issuer, "aud": "app", "sub": "one", "iat": now, "exp": now + 300}
    info = {"sub": "one", "name": "One"}

    def token_response(**overrides):
        token = jwt.encode(claims | overrides, key, algorithm="RS256")
        return httpx.Response(200, json={"id_token": token, "access_token": "test"})

    response = token_response()
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **k: response)
    monkeypatch.setattr(httpx.Client, "get", lambda *a, **k: httpx.Response(200, json=info))
    provider = sso.OidcSsoProvider()
    assert provider.exchange_code("code", "verifier").display_name == "One"
    for response in [
        token_response(iss="different"),
        token_response(aud="different"),
        token_response(exp=now - 20),
        httpx.Response(200, text="invalid"),
        httpx.Response(200, json=[]),
    ]:
        with pytest.raises(Failure) as err:
            provider.exchange_code("code", "verifier")
        assert err.value.status == 401
    response = token_response()
    for info in ({"sub": "two"}, [], {"sub": "one", "active": "false"}):
        with pytest.raises(Failure):
            provider.exchange_code("code", "verifier")
