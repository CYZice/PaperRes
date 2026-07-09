import pytest

from app.core.config import Settings
from app.services.model_gateway import (
    DashScopeModelGateway,
    FakeModelGateway,
    ModelGatewayConfigError,
    ModelGatewayRequestError,
    get_model_gateway,
)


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


def test_get_model_gateway_rejects_unimplemented_provider() -> None:
    with pytest.raises(NotImplementedError, match="not implemented yet"):
        get_model_gateway(make_settings(model_provider="unknown"))


def test_get_model_gateway_supports_dashscope() -> None:
    gateway = get_model_gateway(
        make_settings(
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1",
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
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1/",
            embedding_model="text-embedding-v4",
            embedding_dimension=1024,
        ),
        http_client=http,
    )

    embeddings = gateway.embed_texts(["alpha", "beta"])

    assert embeddings == [[0.1] * 1024, [0.2] * 1024]
    assert http.calls[0][0] == "https://example.test/v1/embeddings"
    assert http.calls[0][1]["Authorization"] == "Bearer key"
    assert http.calls[0][2] == {
        "model": "text-embedding-v4",
        "input": ["alpha", "beta"],
        "dimensions": 1024,
    }


def test_dashscope_embedding_requires_config() -> None:
    gateway = DashScopeModelGateway(make_settings(model_provider="dashscope"))

    with pytest.raises(ModelGatewayConfigError, match="MODEL_API_KEY"):
        gateway.embed_texts(["alpha"])


def test_dashscope_describe_image_requires_config() -> None:
    gateway = DashScopeModelGateway(make_settings(model_provider="dashscope"))

    with pytest.raises(ModelGatewayConfigError, match="MODEL_API_KEY"):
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
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1/",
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
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1/",
            llm_model="qwen3.7-plus",
            llm_timeout_seconds=240,
        ),
        http_client=http,
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"support_type": "direct"}
    assert http.calls[0][0] == "https://example.test/v1/chat/completions"
    assert http.calls[0][2]["model"] == "qwen3.7-plus"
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
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1/",
            llm_model="qwen3.7-plus",
            llm_stream=False,
        ),
        http_client=http,
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"support_type": "direct"}
    assert "stream" not in http.calls[0][2]
    assert http.calls[0][4] is False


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
            model_provider="dashscope",
            model_api_key="key",
            model_base_url="https://example.test/v1/",
            llm_stream=False,
        ),
        http_client=Http(),
    )

    parsed = gateway.complete_json("system", "user")

    assert parsed == {"items": [{"evidence_id": "e1", "support_type": "direct"}]}
