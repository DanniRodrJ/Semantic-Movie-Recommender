from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICES_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=SERVICES_DIR / ".env", extra="ignore")

    database_url: str
    redis_url: str = "redis://localhost:6380/0"
    qdrant_url: str = "http://localhost:6333"

    tmdb_api_key: str = ""
    gemini_api_key: str = ""
    embedding_model: str = "gemini-embedding-2"
    embedding_dim: int = 768
    cost_per_1k_tokens: float = 0.00002
    qdrant_collection: str = "movies"
    event_partitions: int = 8
    catalog_size: int = 500  # spec 001 · RF-1 (D-17)
    telegram_bot_token: str = ""  # spec 001 · RF-30; empty disables alerts
    telegram_chat_id: str = ""
    alert_interval_seconds: int = 900  # spec 002 · RF-28 (D-23): one dead-letter alert at most


def get_settings() -> Settings:
    return Settings()
