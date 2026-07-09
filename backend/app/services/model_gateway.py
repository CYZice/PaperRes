import base64
import json
import logging
import mimetypes
from dataclasses import dataclass
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from typing import Any

import requests

from app.core.config import Settings

logger = logging.getLogger(__name__)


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
        self._require_config()

        try:
            response = self.http.post(
                f"{self.settings.model_base_url.rstrip('/')}/embeddings",
                headers=self._headers(),
                json={
                    "model": self.settings.embedding_model,
                    "input": texts,
                    "dimensions": self.settings.embedding_dimension,
                },
                timeout=60,
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            raise self._request_error("embedding", exc) from exc

        data = body.get("data")
        if not isinstance(data, list):
            raise ModelGatewayRequestError(
                "DashScope embedding failed while parsing response: missing data list."
            )

        items = sorted(data, key=lambda item: item.get("index", 0))
        embeddings = [item.get("embedding") for item in items]
        if len(embeddings) != len(texts) or not all(isinstance(item, list) for item in embeddings):
            raise ModelGatewayRequestError(
                "DashScope embedding failed while parsing response: response size "
                "does not match input."
            )
        return embeddings

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        raise NotImplementedError("DashScope rerank will be implemented in Phase 5/10.")

    def complete_text(self, system: str, user: str) -> str:
        raise NotImplementedError("DashScope text completion will be implemented in Phase 6.")

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        self._require_config()

        payload = {
            "model": self.settings.llm_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
        }
        if self.settings.llm_stream:
            payload["stream"] = True

        try:
            response = self.http.post(
                f"{self.settings.model_base_url.rstrip('/')}/chat/completions",
                headers=self._headers(),
                json=payload,
                timeout=(30, self.settings.llm_timeout_seconds),
                stream=self.settings.llm_stream,
            )
            response.raise_for_status()
            if self.settings.llm_stream:
                content = self._stream_content(response)
            else:
                body = response.json()
                content = body["choices"][0]["message"]["content"]
            logger.warning("DASHSCOPE_JSON_RAW content=%s", str(content)[:4000])
            parsed = self._parse_json_content(content)
        except ModelGatewayRequestError:
            raise
        except Exception as exc:
            raise self._request_error("JSON completion", exc) from exc

        if isinstance(parsed, list):
            logger.warning("DASHSCOPE_JSON_TOP_LEVEL_LIST_WRAPPED item_count=%s", len(parsed))
            return {"items": parsed}
        if not isinstance(parsed, dict):
            logger.warning(
                "DASHSCOPE_JSON_INVALID_TOP_LEVEL type=%s raw=%s",
                type(parsed).__name__,
                str(content)[:1000],
            )
            raise ModelGatewayRequestError(
                "DashScope JSON completion failed while parsing response: "
                "completion did not return an object."
            )
        return parsed

    def _require_config(self) -> None:
        if not self.settings.model_api_key:
            raise ModelGatewayConfigError(
                "MODEL_API_KEY is required for MODEL_PROVIDER=dashscope."
            )
        if not self.settings.model_base_url:
            raise ModelGatewayConfigError(
                "MODEL_BASE_URL is required for MODEL_PROVIDER=dashscope."
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.model_api_key}",
            "Content-Type": "application/json",
        }

    def _request_error(self, operation: str, exc: Exception) -> ModelGatewayRequestError:
        response = getattr(exc, "response", None)
        status_code = getattr(response, "status_code", None)
        if status_code:
            try:
                reason = HTTPStatus(status_code).phrase
            except ValueError:
                reason = "HTTP error"
            return ModelGatewayRequestError(
                f"DashScope {operation} failed with HTTP {status_code} {reason}."
            )
        return ModelGatewayRequestError(f"DashScope {operation} failed: {exc}")

    def _stream_content(self, response) -> str:
        parts = []
        for raw_line in response.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
            if line.startswith("data:"):
                line = line.removeprefix("data:").strip()
            if line == "[DONE]":
                break
            chunk = json.loads(line)
            choice = chunk.get("choices", [{}])[0]
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if content:
                parts.append(content)
            message = choice.get("message") or {}
            message_content = message.get("content")
            if message_content:
                parts.append(message_content)
        if not parts:
            raise ModelGatewayRequestError(
                "DashScope JSON completion failed while parsing stream: no content."
            )
        return "".join(parts)

    def _parse_json_content(self, content) -> Any:
        if isinstance(content, dict):
            return content
        if not isinstance(content, str):
            raise TypeError("message content is not JSON text")
        content = content.strip()
        if content.startswith("```"):
            content = content.strip("`").removeprefix("json").strip()
        return json.loads(content)

    def describe_image(self, image_path: str, context: str | None = None) -> str:
        self._require_config()
        try:
            path = Path(image_path)
            media_type = mimetypes.guess_type(path.name)[0] or "image/png"
            data_url = (
                f"data:{media_type};base64,"
                f"{base64.b64encode(path.read_bytes()).decode('ascii')}"
            )
            response = self.http.post(
                f"{self.settings.model_base_url.rstrip('/')}/chat/completions",
                headers=self._headers(),
                json={
                    "model": self.settings.vision_model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        "Describe this academic figure as JSON with fields "
                                        "figure_type, summary_zh, summary_en, "
                                        "key_observations, axis_info, limitations, keywords, "
                                        "and embedding_text. "
                                        f"Nearby context: {context or ''}"
                                    ),
                                },
                                {"type": "image_url", "image_url": {"url": data_url}},
                            ],
                        }
                    ],
                },
                timeout=(30, self.settings.llm_timeout_seconds),
            )
            response.raise_for_status()
            body = response.json()
            return body["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            raise self._request_error("vision description", exc) from exc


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
