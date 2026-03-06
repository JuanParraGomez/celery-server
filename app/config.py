from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    log_level: str = "INFO"
    api_port: int = 8000

    redis_url: str = "redis://redis:6379/0"
    celery_task_time_limit: int = 300
    celery_task_soft_time_limit: int = 240
    celery_result_expires: int = 3600


settings = Settings()
