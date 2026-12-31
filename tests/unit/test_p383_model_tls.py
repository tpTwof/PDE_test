import asyncio
import ssl
import threading
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from backend.infrastructure import embedding, llm


@pytest.mark.parametrize("stream", [False, True])
def test_client_setup_runs_off_event_loop(monkeypatch, stream):
    loop_thread = threading.get_ident()

    def setup(*args):
        assert threading.get_ident() != loop_thread
        raise RuntimeError("setup stopped")

    monkeypatch.setattr(llm, "_request", setup)
    with pytest.raises(RuntimeError, match="setup stopped"):
        if stream:
            asyncio.run(llm.stream_structured(None, "", "", None))
        else:
            asyncio.run(llm._call(None, None, "", ""))


@pytest.fixture(autouse=True)
def isolated_clients(monkeypatch):
    for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(llm, "_CLIENT_POOL", {})


def test_external_models_load_system_roots(monkeypatch):
    monkeypatch.setattr(embedding.settings, "allow_external_query", True)
    with (
        patch.object(ssl.SSLContext, "load_default_certs", autospec=True) as load,
        patch.object(llm.httpx, "AsyncClient") as chat,
        patch.object(embedding.httpx, "Client") as sync,
        patch.object(llm, "AsyncOpenAI"),
        patch.object(embedding, "OpenAI"),
    ):
        llm._get_client(
            api_key=SecretStr("test"), model="m", base_url="https://example.org", timeout=5
        )
        embedding.OpenAIEmbeddingProvider(api_key="test", base_url="https://example.org")._client()
        for client in (chat, sync):
            kwargs = client.call_args.kwargs
            assert kwargs["trust_env"] and not kwargs["follow_redirects"]
            ctx = kwargs["verify"]
            assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
            assert ctx.get_ca_certs()
            load.assert_any_call(ctx)


@pytest.mark.parametrize("key", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_explicit_ca_not_extended(monkeypatch, key, tmp_path):
    monkeypatch.setenv(key, str(tmp_path / "missing") if key == "SSL_CERT_FILE" else str(tmp_path))
    with patch.object(ssl.SSLContext, "load_default_certs") as load:
        if key == "SSL_CERT_FILE":
            with pytest.raises(FileNotFoundError):
                llm.model_ssl_context(external=True)
        else:
            assert not llm.model_ssl_context(external=True).get_ca_certs()
        load.assert_not_called()


def test_private_model_ignores_external_proxy_and_ca(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "missing.pem")
    with (
        patch.object(ssl.SSLContext, "load_default_certs") as load,
        patch.object(llm.httpx, "AsyncClient") as chat,
        patch.object(llm, "AsyncOpenAI"),
    ):
        llm._get_client(
            api_key=SecretStr("test"), model="m", base_url="https://127.0.0.1", timeout=5
        )
        kwargs = chat.call_args.kwargs
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        assert kwargs["verify"].verify_mode == ssl.CERT_REQUIRED
        load.assert_not_called()
