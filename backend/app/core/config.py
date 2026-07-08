from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Literature KB"
    app_version: str = "0.1.0"
    api_auth_token: str | None = None
    max_upload_bytes: int = 50 * 1024 * 1024
    database_url: str = Field(
        default="postgresql+psycopg://literature:literature@localhost:5432/literature_kb"
    )
    redis_url: str = "redis://localhost:6379/0"
    storage_root: str = "../storage"
    mineru_api_token: str | None = None
    mineru_base_url: str = "https://mineru.net"
    mineru_model_version: str = "vlm"
    mineru_language: str = "ch"
    mineru_enable_table: bool = True
    mineru_enable_formula: bool = True
    mineru_is_ocr: bool = False
    enable_grobid: bool = True
    grobid_base_url: str = "http://localhost:8070"
    grobid_timeout_seconds: int = 120
    model_provider: str = "fake"
    embedding_model: str = "fake-embedding-1024"
    embedding_dimension: int = 1024
    llm_model: str = "fake-llm"
    llm_timeout_seconds: int = 180
    llm_stream: bool = True
    rerank_model: str = "fake-reranker"
    vision_model: str = "fake-vision"
    model_api_key: str | None = None
    model_base_url: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
