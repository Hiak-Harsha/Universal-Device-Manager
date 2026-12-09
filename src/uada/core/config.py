"""Configuration settings for UADA."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from uada.core.enums import OperatingMode


def _default_data_dir() -> Path:
    return Path.home() / ".uada"


class UADASettings(BaseSettings):
    """Application settings loaded from environment or .env."""

    model_config = SettingsConfigDict(
        env_prefix="UADA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(default_factory=_default_data_dir)
    db_path: Path | None = None
    operating_mode: OperatingMode = OperatingMode.ASSISTED
    default_timeout_seconds: int = 30
    log_level: str = "INFO"

    # LLM Provider settings (provider-independent)
    llm_provider: str = "deterministic"  # deterministic | openai | ollama | custom
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str | None = None
    llm_api_key_secret_name: str = "uada_llm_api_key"

    @property
    def resolved_db_path(self) -> Path:
        if self.db_path is not None:
            return self.db_path
        return self.data_dir / "uada.db"

    @property
    def policy_config_path(self) -> Path:
        return self.data_dir / "policy.json"

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.resolved_db_path}"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)


def get_settings() -> UADASettings:
    import json

    settings = UADASettings()
    settings.ensure_dirs()
    if settings.policy_config_path.exists():
        try:
            data = json.loads(settings.policy_config_path.read_text(encoding="utf-8"))
            if "operating_mode" in data:
                settings.operating_mode = OperatingMode(data["operating_mode"])
            if "llm_provider" in data:
                settings.llm_provider = str(data["llm_provider"])
            if "llm_model" in data:
                settings.llm_model = str(data["llm_model"])
            if "llm_base_url" in data:
                settings.llm_base_url = data["llm_base_url"]
        except Exception:
            pass
    return settings
