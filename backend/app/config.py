from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Text2BI API"
    database_url: str = "sqlite:///./text2bi.db"
    db_host: str | None = None
    db_name: str = "text2bi"
    db_username: str = "text2bi"
    db_password: str | None = None
    qwen_api_key: str | None = None
    qwen_model: str = "qwen-plus"
    qwen_vl_model: str = "qwen-vl-max"
    qwen_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    # On AWS: a Bedrock model used with the machine's own role, so no key is stored anywhere.
    bedrock_model: str | None = None
    frontend_origin: str = "http://localhost:5173"
    backend_public_url: str = "http://localhost:8000"
    max_upload_mb: int = 25
    max_workflow_iterations: int = 5
    upload_dir: Path = Path("uploads")
    upload_bucket: str | None = None
    api_root_path: str = ""
    live_connection_secret_prefix: str | None = None
    allow_signup: bool = True
    trust_proxy: bool = False
    allowed_database_hosts: str = ""
    enable_api_docs: bool = False
    # Tokens a day that all visitors together may use from the key above. 0 means no limit.
    shared_daily_tokens: int = 0
    ai_key_file: Path = Path("data/ai-key.secret")
    # Used instead of the file when the website and workers run on different machines.
    ai_key_encryption: str | None = None
    # On AWS: the KMS key that locks people's AI keys. It never leaves KMS, and every use is logged.
    ai_key_kms: str | None = None
    # Public trial: no database connections, no company-site lookups, and data is deleted after a while.
    hosted_demo: bool = False
    demo_keep_days: int = 7
    demo_max_datasets: int = 10
    max_parallel_runs: int = 3
    # With Redis, AI runs go to separate workers (python -m app.worker) and survive restarts.
    redis_url: str | None = None
    job_stale_seconds: int = 30
    frontend_build_dir: Path | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
settings.upload_dir.mkdir(parents=True, exist_ok=True)
