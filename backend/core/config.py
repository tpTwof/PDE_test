from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    data_dir: Path = ROOT / "data"
    database_url: str = ""
    checkpointer_url: str = ""
    allow_external_query: bool = False
    cookie_secure: bool = False
    demo_mode: bool = True
    allow_password_login: bool = True
    sso_enabled: bool = False
    sso_provider: Literal["oidc", "mock"] = "oidc"
    sso_issuer: str = ""
    sso_authorize_url: str = ""
    sso_jwks_url: str = ""
    sso_token_url: str = ""
    sso_userinfo_url: str = ""
    sso_client_id: str = ""
    sso_client_secret: SecretStr = SecretStr("")
    sso_redirect_uri: str = "http://127.0.0.1:8060/api/v1/auth/sso/callback"
    sso_scopes: str = "openid profile email"
    sso_timeout: float = 15
    admin_password: SecretStr = SecretStr("")
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_timeout: float = 30
    planner_llm_provider: Literal["deepseek", "openai"] = "deepseek"
    planner_llm_model: str = ""
    planner_llm_base_url: str = ""
    planner_llm_api_key: SecretStr = SecretStr("")
    planner_llm_timeout: float | None = Field(None, gt=0)
    planner_llm_is_external: bool = True
    generation_llm_provider: Literal["deepseek", "openai"] = "deepseek"
    generation_llm_model: str = ""
    generation_llm_base_url: str = ""
    generation_llm_api_key: SecretStr = SecretStr("")
    generation_llm_timeout: float | None = Field(None, gt=0)
    generation_llm_is_external: bool = True
    summary_llm_provider: Literal["deepseek", "openai"] = "deepseek"
    summary_llm_model: str = ""
    summary_llm_base_url: str = ""
    summary_llm_api_key: SecretStr = SecretStr("")
    summary_llm_timeout: float | None = Field(None, gt=0)
    summary_llm_is_external: bool = True
    router_llm_provider: Literal["deepseek", "openai"] = "deepseek"
    router_llm_enabled: bool = False
    query_plan_mode: Literal["baseline", "contract", "compact"] = "baseline"
    router_llm_is_external: bool = True
    router_llm_base_url: str = "https://api.deepseek.com"
    router_llm_model: str = "deepseek-chat"
    router_llm_api_key: SecretStr = SecretStr("")
    router_llm_timeout: float = 10
    embedding_provider: Literal["local", "openai", "disabled"] = "local"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_api_key: SecretStr = SecretStr("")
    embedding_base_url: str = ""
    embedding_timeout: float = 30
    hf_endpoint: str = ""
    bm25_cache_bytes: int = Field(64 * 1024**2, ge=0)
    bm25_cache_entries: int = Field(5000, ge=0)
    reranker_enabled: bool = False
    reranker_model: str = "BAAI/bge-reranker-v2-m3-int8"
    reranker_model_path: str = ""
    reranker_top_n: int = Field(20, ge=6, le=40)
    reranker_timeout: float = Field(2, gt=0)
    reranker_threads: int = Field(4, ge=1, le=32)
    reranker_batch_size: int = Field(4, gt=0)
    reranker_max_concurrency: int = Field(1, gt=0)
    parallel_retrieval: bool = False
    retrieval_concurrency: int = Field(6, gt=0)
    generation_concurrency: int = Field(4, gt=0)
    generation_per_turn: int = Field(1, ge=1, le=2)
    compact_answer_prompt: bool = False
    compact_verifier_prompt: bool = False
    deduplicate_evidence: bool = False
    verifier_base_url: str = ""
    verifier_api_key: SecretStr = SecretStr("")
    verifier_is_external: bool | None = None
    verifier_provider: Literal["local", "deepseek", "openai"] = "local"
    verifier_model: str = ""
    verifier_port: int = Field(11434, ge=1, le=65535)
    verifier_timeout: float = Field(20, gt=0)
    verifier_concurrency: int = Field(1, gt=0)
    chat_rate_limit_qpm: int = Field(0, ge=0)
    chat_daily_quota: int = Field(0, ge=0)
    turn_timing_enabled: bool = False
    chat_turn_timeout: float = Field(180, gt=0)
    stream_timeout: float = Field(15, gt=0)
    job_shutdown_timeout: float = Field(15, gt=0, le=600)
    lease_seconds: int = Field(90, ge=9, le=3600)


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)


type ModelName = Literal["router", "planner", "generation", "verifier", "summary"]


@dataclass(frozen=True)
class ModelRole:
    provider: str
    model: str
    base_url: str
    api_key: SecretStr
    timeout: float
    is_external: bool
    enabled: bool


def valid_destination(url: str, external: bool) -> bool:
    """Internal endpoints require a literal private or loopback address."""
    try:
        target = urlsplit(url)
        host = target.hostname
        if (
            not host
            or target.username is not None
            or target.query
            or target.fragment
            or target.port == 0
        ):
            return False
        if target.scheme not in ("http", "https") or any(c in url for c in ("\\", " ", "%")):
            return False
        try:
            ip = ip_address(host)
        except ValueError:
            if host.lower().rstrip(".") == "localhost":
                return not external
            return external and target.scheme == "https"
        if external:
            return target.scheme == "https" and ip.is_global
        return ip.is_loopback or (
            ip.is_private and not (ip.is_unspecified or ip.is_link_local or ip.is_reserved)
        )
    except ValueError:
        return False


def model_role(name: ModelName) -> ModelRole:
    prefix = "verifier" if name == "verifier" else name + "_llm"
    provider = getattr(settings, prefix + "_provider")
    external = getattr(settings, prefix + "_is_external")
    if external is None:
        external = provider != "local"
    url = getattr(settings, prefix + "_base_url").rstrip("/")
    model = getattr(settings, prefix + "_model")
    key = getattr(settings, prefix + "_api_key")
    timeout = getattr(settings, prefix + "_timeout") or settings.deepseek_timeout
    if external:
        url = url or settings.deepseek_base_url.rstrip("/")
        model = model or settings.deepseek_model
        # A custom endpoint must have its own credential.
        if not key.get_secret_value() and url == settings.deepseek_base_url.rstrip("/"):
            key = settings.deepseek_api_key
    elif name == "verifier" and provider == "local":
        url = url or f"http://127.0.0.1:{settings.verifier_port}/v1"
    if not external and not key.get_secret_value():
        key = SecretStr("local")
    enabled = bool(model and valid_destination(url, external) and timeout > 0)
    if provider == "local" and external:
        enabled = False
    if name == "router":
        enabled = enabled and settings.router_llm_enabled
    return ModelRole(provider, model, url, key, timeout, external, enabled)
