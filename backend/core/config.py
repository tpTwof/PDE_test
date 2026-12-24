from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    data_dir: Path = ROOT / "data"
    allow_external_query: bool = False
    cookie_secure: bool = False
    demo_mode: bool = True
    admin_password: SecretStr = SecretStr("")
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_timeout: float = 30
    embedding_provider: Literal["local", "openai", "disabled"] = "local"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_api_key: SecretStr = SecretStr("")
    embedding_base_url: str = ""
    embedding_timeout: float = 30
    hf_endpoint: str = ""


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
