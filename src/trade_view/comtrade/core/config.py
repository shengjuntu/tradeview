from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path("stock_data/comtrade")

class Settings(BaseSettings):
    app_name: str = "Global Trade Collector"
    app_env: str = "development"
    app_secret_key: str = ""
    database_url: str = ""
    data_dir: Path = ROOT_DIR
    comtrade_base_url: str = "https://comtradeapi.un.org"
    comtrade_daily_limit: int = 500
    comtrade_safety_reserve: int = 20
    comtrade_requests_per_second: float = 1.0
    comtrade_max_records: int = Field(default=50000, gt=0)
    comtrade_timeout_seconds: float = Field(default=120.0, gt=0, allow_inf_nan=False)
    comtrade_connect_timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    comtrade_max_response_bytes: int = Field(default=256 * 1024 * 1024, gt=0)
    comtrade_http_attempts: int = Field(default=3, ge=1, le=10)
    comtrade_catalog_refresh_seconds: float = Field(default=21600.0, gt=0, allow_inf_nan=False)
    comtrade_catalog_retry_seconds: float = Field(default=60.0, gt=0, allow_inf_nan=False)
    comtrade_scheduler_poll_seconds: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    worker_poll_seconds: float = 1.0
    max_task_attempts: int = Field(default=5, ge=1)
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    model_config = SettingsConfigDict(env_prefix="TRADE_VIEW_", env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def allowed_origins(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]

settings = Settings()
