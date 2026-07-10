from functools import lru_cache

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelEndpointConfig(BaseModel):
    role: str
    provider: str = "fake"
    base_url: str | None = None
    api_key: str | None = None
    model: str
    enabled: bool = True
    timeout_seconds: int = 60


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

    embedding_provider: str = "fake"
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    embedding_model: str = "fake-embedding-1024"
    embedding_dimension: int = 1024

    structured_provider: str = "fake"
    structured_base_url: str | None = None
    structured_api_key: str | None = None
    structured_model: str = "fake-structured"
    structured_timeout_seconds: int = 180
    structured_stream: bool = True

    llm_provider: str = "fake"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str = "fake-llm"
    llm_timeout_seconds: int = 180
    llm_stream: bool = True

    vision_provider: str = "fake"
    vision_base_url: str | None = None
    vision_api_key: str | None = None
    vision_model: str = "fake-vision"

    rerank_provider: str = "fake"
    rerank_base_url: str | None = None
    rerank_api_key: str | None = None
    rerank_model: str = "qwen3-rerank"
    rerank_enabled: bool = False
    rerank_timeout_seconds: int = 60

    @property
    def embedding_endpoint(self) -> ModelEndpointConfig:
        return ModelEndpointConfig(
            role="embedding",
            provider=self.embedding_provider,
            base_url=self.embedding_base_url,
            api_key=self.embedding_api_key,
            model=self.embedding_model,
            timeout_seconds=60,
        )

    @property
    def structured_endpoint(self) -> ModelEndpointConfig:
        return ModelEndpointConfig(
            role="structured",
            provider=self.structured_provider,
            base_url=self.structured_base_url,
            api_key=self.structured_api_key,
            model=self.structured_model,
            timeout_seconds=self.structured_timeout_seconds,
        )

    @property
    def llm_endpoint(self) -> ModelEndpointConfig:
        return ModelEndpointConfig(
            role="llm",
            provider=self.llm_provider,
            base_url=self.llm_base_url,
            api_key=self.llm_api_key,
            model=self.llm_model,
            timeout_seconds=self.llm_timeout_seconds,
        )

    @property
    def vision_endpoint(self) -> ModelEndpointConfig:
        return ModelEndpointConfig(
            role="vision",
            provider=self.vision_provider,
            base_url=self.vision_base_url,
            api_key=self.vision_api_key,
            model=self.vision_model,
            timeout_seconds=self.llm_timeout_seconds,
        )

    @property
    def rerank_endpoint(self) -> ModelEndpointConfig:
        return ModelEndpointConfig(
            role="rerank",
            provider=self.rerank_provider,
            base_url=self.rerank_base_url,
            api_key=self.rerank_api_key,
            model=self.rerank_model,
            enabled=self.rerank_enabled,
            timeout_seconds=self.rerank_timeout_seconds,
        )

    @property
    def model_endpoints(self) -> list[ModelEndpointConfig]:
        return [
            self.embedding_endpoint,
            self.structured_endpoint,
            self.llm_endpoint,
            self.vision_endpoint,
            self.rerank_endpoint,
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
