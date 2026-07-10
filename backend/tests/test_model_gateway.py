import json

import pytest

from app.core.config import Settings
from app.services.model_gateway import (
    DashScopeModelGateway,
    FakeModelGateway,
    ModelGatewayConfigError,
    ModelGatewayRequestError,
    get_model_gateway,
)
from app.services.trace import TraceCollector, TraceContext


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_fake_embedding_count_and_dimension() -> None:
    settings = make_settings(embedding_dimension=8)
    gateway = FakeModelGateway(settings)

    embeddings = gateway.embed_texts(["alpha", "beta"])

    assert len(embeddings) == 2
    assert all(len(item) == 8 for item in embeddings)


def test_fake_embedding_is_stable() -> None:
    settings = make_settings(embedding_dimension=8)
    gateway = FakeModelGateway(settings)

    assert gateway.embed_texts(["alpha"]) == gateway.embed_texts(["alpha"])


def test_fake_rerank_returns_valid_top_k() -> None:
    gateway = FakeModelGateway(make_settings())

    results = gateway.rerank("graph neural", ["graph model", "plain text", "neural graph"], 2)

    assert len(results) == 2
    assert [item.index for item in results] == [2, 0]
    assert all(0 <= item.index < 3 for item in results)
    assert all(0.0 <= item.score <= 1.0 for item in results)


def test_fake_completion_and_image_description_are_stable() -> None:
    gateway = FakeModelGateway(make_settings())

    assert gateway.complete_text("system", "hello") == "fake completion: hello"
    assert gateway.complete_json("system", "hello") == {
        "provider": "fake",
        "system": "system",
        "user": "hello",
    }
    assert gateway.describe_image("figures/chart.png", "accuracy curve") == (
        "fake image description for chart.png: accuracy curve"
    )


def test_model_trace_does_not_log_prompt(caplog) -> None:
    gateway = FakeModelGateway(make_settings())
    context = TraceContext(request_id="req_model", operation="model.test")

    with caplog.at_level("INFO", logger="app.trace"):
        with TraceCollector(context):
            gateway.complete_json("system secret", "user secret")

    log_text = "\n".join(record.message for record in caplog.records)
    assert "system secret" not in log_text
    assert "user secret" not in log_text
    assert "complete_json" in log_text


def test_get_model_gateway_rejects_unimplemented_provider() -> None:
    with pytest.raises(NotImplementedError, match="not implemented yet"):
        get_model_gateway(make_settings(embedding_provider="unknown"))


def test_get_model_gateway_supports_dashscope() -> None:
    gateway = get_model_gateway(
        make_settings(
            embedding_provider="dashscope",
            embedding_api_key="key",
            embedding_base_url="https://example.test/v1",
        )
    )

    assert isinstance(gateway, DashScopeModelGateway)


def test_dashscope_embedding_request_shape() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {
                "data": [
                    {"index": 1, "embedding": [0.2] * 1024},
                    {"index": 0, "embedding": [0.1] * 1024},
                ]
            }

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout):
            self.calls.append((url, headers, json, timeout))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            embedding_provider="dashscope",
            embedding_api_key="embedding-key",
            embedding_base_url="https://embedding.test/v1/",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
        ),
        http_client=http,
    )

    embeddings = gateway.embed_texts(["alpha", "beta"])

    assert embeddings == [[0.1] * 1024, [0.2] * 1024]
    assert http.calls[0][0] == "https://embedding.test/v1/embeddings"
    assert http.calls[0][1]["Authorization"] == "Bearer embedding-key"
    assert http.calls[0][2] == {
        "model": "text-embedding-v4",
        "input": ["alpha", "beta"],
        "dimensions": 1024,
    }


def test_dashscope_embedding_requires_config() -> None:
    gateway = DashScopeModelGateway(make_settings(embedding_provider="dashscope"))

    with pytest.raises(ModelGatewayConfigError, match="EMBEDDING_API_KEY"):
        gateway.embed_texts(["alpha"])


def test_model_trace_finishes_on_config_error(caplog) -> None:
    gateway = DashScopeModelGateway(make_settings(embedding_provider="dashscope"))
    context = TraceContext(request_id="req_config", operation="model.config")

    with caplog.at_level("INFO", logger="app.trace"):
        with TraceCollector(context):
            with pytest.raises(ModelGatewayConfigError):
                gateway.embed_texts(["alpha"])

    model_calls = [
        json.loads(record.message)
        for record in caplog.records
        if record.name == "app.trace"
        and json.loads(record.message).get("event") == "model_call"
    ]
    assert model_calls[-1]["metadata"]["operation"] == "embed_texts"
    assert model_calls[-1]["metadata"]["status"] == "error"
    assert model_calls[-1]["metadata"]["error_type"] == "ModelGatewayConfigError"


def test_dashscope_describe_image_requires_config() -> None:
    gateway = DashScopeModelGateway(make_settings(vision_provider="dashscope"))

    with pytest.raises(ModelGatewayConfigError, match="VISION_API_KEY"):
        gateway.describe_image("missing.png")


def test_dashscope_embedding_reports_http_status_without_key() -> None:
    class HttpError(Exception):
        def __init__(self) -> None:
            super().__init__("secret key should not leak")
            self.response = type("ResponseInfo", (), {"status_code": 429})()

    class Response:
        def raise_for_status(self) -> None:
            raise HttpError()

    class Http:
        def post(self, url, headers, json, timeout):
            return Response()

    gateway = DashScopeModelGateway(
        make_settings(
            embedding_provider="dashscope",
            embedding_api_key="key",
            embedding_base_url="https://example.test/v1/",
        ),
        http_client=Http(),
    )

    with pytest.raises(ModelGatewayRequestError) as exc_info:
        gateway.embed_texts(["alpha"])

    message = str(exc_info.value)
    assert "DashScope embedding failed with HTTP 429 Too Many Requests" in message
    assert "key" not in message


def test_dashscope_complete_json_stream_request_shape() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def iter_lines(self, decode_unicode):
            return iter(
                [
                    'data: {"choices":[{"delta":{"content":"{\\"support_type\\":"}}]}',
                    'data: {"choices":[{"delta":{"content":"\\"direct\\"}"}}]}',
                    "data: [DONE]",
                ]
            )

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout, stream=False):
            self.calls.append((url, headers, json, timeout, stream))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            structured_provider="dashscope",
            structured_api_key="structured-key",
            structured_base_url="https://structured.test/v1/",
            structured_model="qwen-json",
            structured_timeout_seconds=240,
        ),
        http_client=http,
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"support_type": "direct"}
    assert http.calls[0][0] == "https://structured.test/v1/chat/completions"
    assert http.calls[0][1]["Authorization"] == "Bearer structured-key"
    assert http.calls[0][2]["model"] == "qwen-json"
    assert http.calls[0][2]["stream"] is True
    assert http.calls[0][2]["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]
    assert http.calls[0][3] == (30, 240)
    assert http.calls[0][4] is True


def test_dashscope_complete_json_non_stream_request_shape() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"support_type":"direct"}'}}]}

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout, stream=False):
            self.calls.append((url, headers, json, timeout, stream))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            structured_provider="dashscope",
            structured_api_key="structured-key",
            structured_base_url="https://structured.test/v1/",
            structured_model="qwen-json",
            structured_stream=False,
        ),
        http_client=http,
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"support_type": "direct"}
    assert "stream" not in http.calls[0][2]
    assert http.calls[0][4] is False


def test_dashscope_complete_text_uses_llm_endpoint() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"choices": [{"message": {"content": "plain answer"}}]}

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout, stream=False):
            self.calls.append((url, headers, json, timeout, stream))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            llm_provider="dashscope",
            llm_api_key="llm-key",
            llm_base_url="https://llm.test/v1/",
            llm_model="qwen-text",
            llm_timeout_seconds=90,
            llm_stream=False,
        ),
        http_client=http,
    )

    assert gateway.complete_text("system", "user") == "plain answer"
    assert http.calls[0][0] == "https://llm.test/v1/chat/completions"
    assert http.calls[0][1]["Authorization"] == "Bearer llm-key"
    assert http.calls[0][2]["model"] == "qwen-text"
    assert http.calls[0][3] == (30, 90)


def test_dashscope_describe_image_uses_vision_endpoint(tmp_path) -> None:
    image = tmp_path / "figure.png"
    image.write_bytes(b"fake image")

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"choices": [{"message": {"content": "vision json"}}]}

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout):
            self.calls.append((url, headers, json, timeout))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            vision_provider="dashscope",
            vision_api_key="vision-key",
            vision_base_url="https://vision.test/v1/",
            vision_model="qwen-vl-plus",
            llm_timeout_seconds=75,
        ),
        http_client=http,
    )

    assert gateway.describe_image(str(image), "caption") == "vision json"
    assert http.calls[0][0] == "https://vision.test/v1/chat/completions"
    assert http.calls[0][1]["Authorization"] == "Bearer vision-key"
    assert http.calls[0][2]["model"] == "qwen-vl-plus"
    assert http.calls[0][3] == (30, 75)


def test_dashscope_rerank_request_shape() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {
                "results": [
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 0, "relevance_score": 0.4},
                ]
            }

    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout):
            self.calls.append((url, headers, json, timeout))
            return Response()

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(
            rerank_provider="dashscope",
            rerank_api_key="rerank-key",
            rerank_base_url="https://rerank.test/compatible-mode/v1",
            rerank_model="qwen3-rerank",
            rerank_enabled=True,
            rerank_timeout_seconds=45,
        ),
        http_client=http,
    )

    results = gateway.rerank("query", ["doc a", "doc b"], 2)

    assert [item.index for item in results] == [1, 0]
    assert [item.score for item in results] == [0.9, 0.4]
    assert http.calls[0][0] == "https://rerank.test/compatible-mode/v1/reranks"
    assert http.calls[0][1]["Authorization"] == "Bearer rerank-key"
    assert http.calls[0][2] == {
        "model": "qwen3-rerank",
        "query": "query",
        "documents": ["doc a", "doc b"],
        "top_n": 2,
    }
    assert http.calls[0][3] == (30, 45)


def test_dashscope_rerank_parses_output_results() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {"output": {"results": [{"index": 0, "relevance_score": 0.7}]}}

    class Http:
        def post(self, url, headers, json, timeout):
            return Response()

    gateway = DashScopeModelGateway(
        make_settings(
            rerank_provider="dashscope",
            rerank_api_key="key",
            rerank_base_url="https://rerank.test/compatible-mode/v1",
            rerank_enabled=True,
        ),
        http_client=Http(),
    )

    results = gateway.rerank("query", ["doc"], 1)

    assert len(results) == 1
    assert results[0].index == 0
    assert results[0].score == 0.7


def test_dashscope_rerank_requires_config() -> None:
    gateway = DashScopeModelGateway(make_settings(rerank_provider="dashscope", rerank_enabled=True))

    with pytest.raises(ModelGatewayConfigError, match="RERANK_API_KEY"):
        gateway.rerank("query", ["doc"], 1)


def test_rerank_disabled_uses_fake_fallback() -> None:
    class Http:
        def __init__(self) -> None:
            self.calls = []

        def post(self, url, headers, json, timeout):
            self.calls.append((url, headers, json, timeout))
            raise AssertionError("HTTP should not be called")

    http = Http()
    gateway = DashScopeModelGateway(
        make_settings(rerank_provider="dashscope", rerank_enabled=False),
        http_client=http,
    )

    results = gateway.rerank("alpha", ["alpha text", "beta text"], 1)

    assert results[0].index == 0
    assert http.calls == []


def test_dashscope_complete_json_wraps_top_level_list() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '[{"evidence_id":"e1","support_type":"direct"}]'
                        }
                    }
                ]
            }

    class Http:
        def post(self, url, headers, json, timeout, stream=False):
            return Response()

    gateway = DashScopeModelGateway(
        make_settings(
            structured_provider="dashscope",
            structured_api_key="key",
            structured_base_url="https://example.test/v1/",
            structured_stream=False,
        ),
        http_client=Http(),
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"items": [{"evidence_id": "e1", "support_type": "direct"}]}
