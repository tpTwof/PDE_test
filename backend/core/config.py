from pathlib import Path
from typing import Literal

from pydantic import SecretStr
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
    router_llm_enabled: bool = False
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


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
