from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

import requests

from app.core.config import Settings


@dataclass(frozen=True)
class RerankResult:
    index: int
    score: float


class ModelGateway:
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        raise NotImplementedError

    def complete_text(self, system: str, user: str) -> str:
        raise NotImplementedError

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        raise NotImplementedError

    def describe_image(self, image_path: str, context: str | None = None) -> str:
        raise NotImplementedError


class ModelGatewayError(Exception):
    pass


class ModelGatewayConfigError(ModelGatewayError):
    pass


class ModelGatewayRequestError(ModelGatewayError):
    pass


class FakeModelGateway(ModelGateway):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._embedding(text) for text in texts]

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        query_terms = set(query.lower().split())
        results = []
        for index, document in enumerate(documents):
            document_terms = set(document.lower().split())
            overlap = len(query_terms & document_terms)
            score = overlap / max(1, len(query_terms))
            results.append(RerankResult(index=index, score=score))
        return sorted(results, key=lambda item: (-item.score, item.index))[: max(0, top_k)]

    def complete_text(self, system: str, user: str) -> str:
        return f"fake completion: {user}"

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        return {
            "provider": "fake",
            "system": system,
            "user": user,
        }

    def describe_image(self, image_path: str, context: str | None = None) -> str:
        name = Path(image_path).name
        if context:
            return f"fake image description for {name}: {context}"
        return f"fake image description for {name}"

    def _embedding(self, text: str) -> list[float]:
        digest = sha256(text.encode("utf-8")).digest()
        dimension = self.settings.embedding_dimension
        return [(digest[index % len(digest)] / 255.0) * 2.0 - 1.0 for index in range(dimension)]


class DashScopeModelGateway(ModelGateway):
    def __init__(self, settings: Settings, http_client=requests) -> None:
        self.settings = settings
        self.http = http_client

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.settings.model_api_key:
            raise ModelGatewayConfigError("MODEL_API_KEY is required for MODEL_PROVIDER=dashscope.")
        if not self.settings.model_base_url:
            raise ModelGatewayConfigError(
                "MODEL_BASE_URL is required for MODEL_PROVIDER=dashscope."
            )

        response = self.http.post(
            f"{self.settings.model_base_url.rstrip('/')}/embeddings",
            headers={
                "Authorization": f"Bearer {self.settings.model_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.settings.embedding_model,
                "input": texts,
                "dimensions": self.settings.embedding_dimension,
            },
            timeout=60,
        )
        try:
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise ModelGatewayRequestError(f"DashScope embedding request failed: {exc}") from exc

        data = body.get("data")
        if not isinstance(data, list):
            raise ModelGatewayRequestError("DashScope embedding response missing data list.")

        items = sorted(data, key=lambda item: item.get("index", 0))
        embeddings = [item.get("embedding") for item in items]
        if len(embeddings) != len(texts) or not all(isinstance(item, list) for item in embeddings):
            raise ModelGatewayRequestError(
                "DashScope embedding response size does not match input."
            )
        return embeddings

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        raise NotImplementedError("DashScope rerank will be implemented in Phase 5/10.")

    def complete_text(self, system: str, user: str) -> str:
        raise NotImplementedError("DashScope text completion will be implemented in Phase 6.")

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        raise NotImplementedError("DashScope JSON completion will be implemented in Phase 6.")

    def describe_image(self, image_path: str, context: str | None = None) -> str:
        raise NotImplementedError("DashScope vision description will be implemented in Phase 11.")


def get_model_gateway(settings: Settings, http_client=requests) -> ModelGateway:
    provider = settings.model_provider.lower()
    if provider == "fake":
        return FakeModelGateway(settings)
    if provider == "dashscope":
        return DashScopeModelGateway(settings, http_client=http_client)
    raise NotImplementedError(
        f"Model provider '{settings.model_provider}' is not implemented yet. "
        "Use MODEL_PROVIDER=fake for local development."
    )
