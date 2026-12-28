from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["local", "test"] = "local"
    database_url: str = "postgresql+asyncpg://didi_escort@127.0.0.1:5544/didi_escort"
    database_url_test: str = ""
    jwt_secret: SecretStr = SecretStr("")
    access_minutes: int = 120
    refresh_days: int = 7
    device_hours: int = 24
    agent_mode: Literal["local", "model"] = "local"
    agent_base_url: str = ""
    agent_model: str = ""
    agent_api_key: SecretStr = SecretStr("")


@lru_cache
def get_settings() -> Settings:
    return Settings()
