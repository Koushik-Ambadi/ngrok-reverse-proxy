"""Configuration settings for the dedicated ngrok reverse proxy."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProxySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    ngrok_url: str = ""
    ngrok_auth_token: SecretStr = SecretStr("")
    mcp_owner_password: SecretStr = SecretStr("")

    proxy_bind_host: str = "127.0.0.1"
    proxy_port: int = Field(default=8766, ge=1, le=65535)

    primary_upstream_url: str = "http://127.0.0.1:8767"

    finance_upstream_url: str = "http://127.0.0.1:8785"
    finance_port: int = Field(default=8785, ge=1, le=65535)
    finance_mcp_upstream_url: str = "http://127.0.0.1:8765"
    finance_mcp_port: int = Field(default=8765, ge=1, le=65535)
    finance_app_dir: str = r"D:\STRUCTURAL EVALUATION ENGINE"

    oauth_db_path: str = r"D:\personalAssistant\.runtime\mcp\oauth.sqlite3"
    runtime_path: str = ".runtime"
    routes_config_path: str = "routes.json"

    ngrok_request_budget: int = Field(default=16000, ge=100, le=19000)
    ngrok_transfer_budget: int = Field(default=800_000_000, ge=1_000_000, le=900_000_000)
    ngrok_requests_per_minute: int = Field(default=60, ge=5, le=300)

    def resolved_oauth_db(self, root: Path | None = None) -> Path:
        candidate = Path(self.oauth_db_path)
        if candidate.is_absolute() or root is None:
            return candidate
        return root / candidate

    def resolved_runtime(self, root: Path | None = None) -> Path:
        candidate = Path(self.runtime_path)
        if candidate.is_absolute() or root is None:
            return candidate
        return root / candidate


@lru_cache
def get_settings() -> ProxySettings:
    return ProxySettings()
