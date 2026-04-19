"""Application settings loaded from environment variables or .env file.

All values have sensible defaults for local development. Override via
environment variables or a .env file in the project root for production.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://chat:chat@localhost:5432/chat"
    redis_url: str = "redis://localhost:6379/0"
    secret_key: str = "change-me-in-production-32-chars-min"

    # Session config
    session_cookie_name: str = "sid"
    session_ttl_seconds: int = 60 * 60 * 24 * 30  # 30 days

    # Upload limits
    max_file_size: int = 20 * 1024 * 1024   # 20 MB
    max_image_size: int = 3 * 1024 * 1024   # 3 MB
    max_message_bytes: int = 3 * 1024        # 3 KB

    # Presence
    tab_heartbeat_interval: int = 30  # seconds
    tab_ttl: int = 70                 # seconds
    afk_threshold: int = 60           # seconds

    uploads_dir: str = "./uploads"
    debug: bool = False


settings = Settings()
