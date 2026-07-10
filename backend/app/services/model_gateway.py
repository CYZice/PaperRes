import base64
import json
import logging
import mimetypes
import time
from dataclasses import dataclass
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from typing import Any

import requests

from app.core.config import ModelEndpointConfig, Settings
from app.services.trace import get_current_trace

logger = logging.getLogger(__name__)
trace_logger = logging.getLogger("app.trace")


def _start_model_trace(operation: str, provider: str, model: str | None):
    context = get_current_trace()
    if context is None:
        return None
    context.increment("model_calls")
    return {
        "trace_id": context.trace_id,
        "request_id": context.request_id,
        "paper_id": context.paper_id,
        "operation": operation,
        "provider": provider,
        "model": model,
        "started_at": time.perf_counter(),
    }


def _finish_model_trace(span, status: str = "success", error_type: str | None = None) -> None:
    if span is None:
        return
    trace_logger.info(
        json.dumps(
            {
                "event": "model_call",
                "trace_id": span["trace_id"],
                "request_id": span["request_id"],
                "paper_id": span["paper_id"],
                "metadata": {
                    "operation": span["operation"],
                    "provider": span["provider"],
                    "model": span["model"],
                    "latency_ms": int((time.perf_counter() - span["started_at"]) * 1000),
                    "status": status,
                    "error_type": error_type,
                },
            },
            ensure_ascii=False,
            default=str,
        )
    )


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
        span = _start_model_trace("embed_texts", "fake", self.settings.embedding_model)
        try:
            result = [self._embedding(text) for text in texts]
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise
        _finish_model_trace(span)
        return result

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        span = _start_model_trace("rerank", "fake", self.settings.rerank_model)
        query_terms = set(query.lower().split())
        results = []
        for index, document in enumerate(documents):
            document_terms = set(document.lower().split())
            overlap = len(query_terms & document_terms)
            score = overlap / max(1, len(query_terms))
            results.append(RerankResult(index=index, score=score))
        result = sorted(results, key=lambda item: (-item.score, item.index))[: max(0, top_k)]
        _finish_model_trace(span)
        return result

    def complete_text(self, system: str, user: str) -> str:
        span = _start_model_trace("complete_text", "fake", self.settings.llm_model)
        result = f"fake completion: {user}"
        _finish_model_trace(span)
        return result

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        span = _start_model_trace("complete_json", "fake", self.settings.structured_model)
        if "科学文献证据核验器" in system:
            result = self._fake_verifier_json(user)
            _finish_model_trace(span)
            return result
        result = {
            "provider": "fake",
            "system": system,
            "user": user,
        }
        _finish_model_trace(span)
        return result

    def describe_image(self, image_path: str, context: str | None = None) -> str:
        span = _start_model_trace("describe_image", "fake", self.settings.vision_model)
        name = Path(image_path).name
        if context:
            result = f"fake image description for {name}: {context}"
        else:
            result = f"fake image description for {name}"
        _finish_model_trace(span)
        return result

    def _fake_verifier_json(self, user: str) -> dict[str, Any]:
        try:
            payload = json.loads(user)
        except json.JSONDecodeError:
            return {
                "verdict": "unverified",
                "support_type": "unsupported",
                "support_score": 0.0,
                "reason": "Verifier input was invalid.",
            }
        claim = str(payload.get("claim") or "")
        text = " ".join(
            str(payload.get(key) or "")
            for key in ("evidence_quote", "evidence_context")
        )
        claim_lower = claim.lower()
        text_lower = text.lower()
        if claim_lower and claim_lower in text_lower:
            return {
                "verdict": "verified",
                "support_type": "direct",
                "support_score": 0.95,
                "reason": "Evidence directly contains the claim.",
            }
        claim_terms = set(claim_lower.split())
        text_terms = set(text_lower.split())
        overlap = len(claim_terms & text_terms) / max(1, len(claim_terms))
        if (
            any(term in claim_lower for term in ("reduce", "reduces", "reduced", "lower"))
            and any(term in text_lower for term in ("higher", "increase", "requires higher"))
        ):
            return {
                "verdict": "contradicted",
                "support_type": "contradictory",
                "support_score": 0.8,
                "reason": "Evidence appears to contradict the claim.",
            }
        if overlap >= 0.35:
            return {
                "verdict": "partially_supported",
                "support_type": "background",
                "support_score": max(0.55, min(0.8, overlap)),
                "reason": "Evidence is related but incomplete.",
            }
        return {
            "verdict": "unverified",
            "support_type": "unsupported",
            "support_score": max(0.0, min(0.5, overlap)),
            "reason": "Evidence does not establish the claim.",
        }

    def _embedding(self, text: str) -> list[float]:
        digest = sha256(text.encode("utf-8")).digest()
        dimension = self.settings.embedding_dimension
        return [(digest[index % len(digest)] / 255.0) * 2.0 - 1.0 for index in range(dimension)]


class DashScopeModelGateway(ModelGateway):
    def __init__(self, settings: Settings, http_client=requests) -> None:
        self.settings = settings
        self.http = http_client
        self.fake = FakeModelGateway(settings)

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        endpoint = self.settings.embedding_endpoint
        if endpoint.provider.lower() == "fake":
            return self.fake.embed_texts(texts)
        span = _start_model_trace("embed_texts", endpoint.provider, endpoint.model)
        self._require_config_with_trace(endpoint, span)

        try:
            response = self.http.post(
                f"{endpoint.base_url.rstrip('/')}/embeddings",
                headers=self._headers(endpoint),
                json={
                    "model": endpoint.model,
                    "input": texts,
                    "dimensions": self.settings.embedding_dimension,
                },
                timeout=60,
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise self._request_error("embedding", exc) from exc

        data = body.get("data")
        if not isinstance(data, list):
            _finish_model_trace(span, status="error", error_type="ModelGatewayRequestError")
            raise ModelGatewayRequestError(
                "DashScope embedding failed while parsing response: missing data list."
            )

        items = sorted(data, key=lambda item: item.get("index", 0))
        embeddings = [item.get("embedding") for item in items]
        if len(embeddings) != len(texts) or not all(isinstance(item, list) for item in embeddings):
            _finish_model_trace(span, status="error", error_type="ModelGatewayRequestError")
            raise ModelGatewayRequestError(
                "DashScope embedding failed while parsing response: response size "
                "does not match input."
            )
        _finish_model_trace(span)
        return embeddings

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        endpoint = self.settings.rerank_endpoint
        if not endpoint.enabled or endpoint.provider.lower() == "fake":
            return self.fake.rerank(query, documents, top_k)
        span = _start_model_trace("rerank", endpoint.provider, endpoint.model)
        self._require_config_with_trace(endpoint, span)
        if not documents:
            _finish_model_trace(span)
            return []

        try:
            response = self.http.post(
                f"{endpoint.base_url.rstrip('/')}/reranks",
                headers=self._headers(endpoint),
                json={
                    "model": endpoint.model,
                    "query": query,
                    "documents": documents,
                    "top_n": min(max(0, top_k), len(documents)),
                },
                timeout=(30, endpoint.timeout_seconds),
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise self._request_error("rerank", exc) from exc

        results = body.get("results")
        if results is None and isinstance(body.get("output"), dict):
            results = body["output"].get("results")
        if not isinstance(results, list):
            _finish_model_trace(span, status="error", error_type="ModelGatewayRequestError")
            raise ModelGatewayRequestError(
                "DashScope rerank failed while parsing response: missing results list."
            )

        parsed = []
        for item in results:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            score = item.get("relevance_score")
            if isinstance(index, int) and isinstance(score, int | float):
                parsed.append(RerankResult(index=index, score=float(score)))
        result = parsed[: max(0, top_k)]
        _finish_model_trace(span)
        return result

    def complete_text(self, system: str, user: str) -> str:
        endpoint = self.settings.llm_endpoint
        if endpoint.provider.lower() == "fake":
            return self.fake.complete_text(system, user)
        span = _start_model_trace("complete_text", endpoint.provider, endpoint.model)
        self._require_config_with_trace(endpoint, span)
        try:
            content = self._chat_completion(
                endpoint,
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                stream=self.settings.llm_stream,
                operation="text completion",
            )
        except Exception as exc:
            if isinstance(exc, ModelGatewayRequestError):
                _finish_model_trace(span, status="error", error_type=type(exc).__name__)
                raise
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise self._request_error("text completion", exc) from exc
        _finish_model_trace(span)
        return content.strip()

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        endpoint = self.settings.structured_endpoint
        if endpoint.provider.lower() == "fake":
            return self.fake.complete_json(system, user)
        span = _start_model_trace("complete_json", endpoint.provider, endpoint.model)
        self._require_config_with_trace(endpoint, span)

        try:
            content = self._chat_completion(
                endpoint,
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={"type": "json_object"},
                stream=self.settings.structured_stream,
                operation="JSON completion",
            )
            logger.warning("DASHSCOPE_JSON_RAW content=%s", str(content)[:4000])
            parsed = self._parse_json_content(content)
        except ModelGatewayRequestError:
            _finish_model_trace(span, status="error", error_type="ModelGatewayRequestError")
            raise
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise self._request_error("JSON completion", exc) from exc

        if isinstance(parsed, list):
            logger.warning("DASHSCOPE_JSON_TOP_LEVEL_LIST_WRAPPED item_count=%s", len(parsed))
            _finish_model_trace(span)
            return {"items": parsed}
        if not isinstance(parsed, dict):
            logger.warning(
                "DASHSCOPE_JSON_INVALID_TOP_LEVEL type=%s raw=%s",
                type(parsed).__name__,
                str(content)[:1000],
            )
            _finish_model_trace(span, status="error", error_type="ModelGatewayRequestError")
            raise ModelGatewayRequestError(
                "DashScope JSON completion failed while parsing response: "
                "completion did not return an object."
            )
        _finish_model_trace(span)
        return parsed

    def _chat_completion(
        self,
        endpoint: ModelEndpointConfig,
        messages: list[dict],
        response_format: dict | None = None,
        stream: bool = False,
        operation: str = "chat completion",
    ) -> str:
        payload = {
            "model": endpoint.model,
            "messages": messages,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if stream:
            payload["stream"] = True

        response = self.http.post(
            f"{endpoint.base_url.rstrip('/')}/chat/completions",
            headers=self._headers(endpoint),
            json=payload,
            timeout=(30, endpoint.timeout_seconds),
            stream=stream,
        )
        response.raise_for_status()
        if stream:
            return self._stream_content(response, operation)
        body = response.json()
        return body["choices"][0]["message"]["content"]

    def _require_config(self, endpoint: ModelEndpointConfig) -> None:
        if endpoint.provider.lower() != "dashscope":
            raise ModelGatewayConfigError(
                f"Provider '{endpoint.provider}' is not implemented for role "
                f"{endpoint.role}."
            )
        prefix = endpoint.role.upper()
        if not endpoint.api_key:
            raise ModelGatewayConfigError(
                f"{prefix}_API_KEY is required for {prefix}_PROVIDER=dashscope."
            )
        if not endpoint.base_url:
            raise ModelGatewayConfigError(
                f"{prefix}_BASE_URL is required for {prefix}_PROVIDER=dashscope."
            )

    def _require_config_with_trace(self, endpoint: ModelEndpointConfig, span) -> None:
        try:
            self._require_config(endpoint)
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise

    def _headers(self, endpoint: ModelEndpointConfig) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {endpoint.api_key}",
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

    def _stream_content(self, response, operation: str = "JSON completion") -> str:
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
                f"DashScope {operation} failed while parsing stream: no content."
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
        endpoint = self.settings.vision_endpoint
        if endpoint.provider.lower() == "fake":
            return self.fake.describe_image(image_path, context)
        span = _start_model_trace("describe_image", endpoint.provider, endpoint.model)
        self._require_config_with_trace(endpoint, span)
        try:
            path = Path(image_path)
            media_type = mimetypes.guess_type(path.name)[0] or "image/png"
            data_url = (
                f"data:{media_type};base64,"
                f"{base64.b64encode(path.read_bytes()).decode('ascii')}"
            )
            response = self.http.post(
                f"{endpoint.base_url.rstrip('/')}/chat/completions",
                headers=self._headers(endpoint),
                json={
                    "model": endpoint.model,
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
                timeout=(30, endpoint.timeout_seconds),
            )
            response.raise_for_status()
            body = response.json()
            result = body["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            _finish_model_trace(span, status="error", error_type=type(exc).__name__)
            raise self._request_error("vision description", exc) from exc
        _finish_model_trace(span)
        return result


def get_model_gateway(settings: Settings, http_client=requests) -> ModelGateway:
    endpoints = [
        endpoint
        for endpoint in settings.model_endpoints
        if endpoint.enabled or endpoint.role != "rerank"
    ]
    providers = {endpoint.provider.lower() for endpoint in endpoints}
    unsupported = sorted(providers - {"fake", "dashscope"})
    if unsupported:
        raise NotImplementedError(
            f"Model provider(s) {', '.join(unsupported)!r} are not implemented yet. "
            "Use role-specific providers fake or dashscope."
        )
    if providers == {"fake"}:
        return FakeModelGateway(settings)
    return DashScopeModelGateway(settings, http_client=http_client)
